"""Outlook data files (.pst/.ost): the incremental sync of mailbox.py, against a fake of pst.py.

No real data file is parsed here (none can be made without Outlook): pst.py is the only module that
calls libpff, and these tests stand in for it with objects that answer the same calls.
"""
import datetime as dt
import time
from pathlib import Path

import duckdb
import pytest

from askdb import ingest, mail, mailbox, pst, scoped, sources
from askdb.config import Project
from askdb.db import run_query
from askdb.model import build_warehouse

M = mailbox


def u(value: str):
    return (M.UNICODE, value.encode("utf-16-le"))


def ft(when: dt.datetime):
    ticks = int((when - dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)).total_seconds() * 10_000_000)
    return (0x0040, ticks.to_bytes(8, "little"))


def i32(value: int):
    return (0x0003, value.to_bytes(4, "little"))


class Node:
    def __init__(self, ident, props):
        self._id, self._props = ident, props

    @property
    def id(self):
        return self._id

    def props(self, tags):
        return {t: self._props[t] for t in tags if t in self._props}


class Message(Node):
    def __init__(self, ident, props, attachments=(), broken=False, reads=None):
        super().__init__(ident, props)
        self._attachments, self.broken, self.reads = list(attachments), broken, reads

    def props(self, tags):
        if self.broken and M.BODY in tags:
            raise OSError("libpff_item: unable to read")
        if M.BODY in tags and self.reads is not None:
            self.reads.append(self._id)
        return super().props(tags)

    def attachments(self, most):
        return iter(self._attachments[:most])

    def attachment_count(self):
        return len(self._attachments)


class Folder(Node):
    def __init__(self, ident, name, messages=(), children=(), marks=None, container="IPF.Note"):
        props = {M.DISPLAY_NAME: u(name), M.CONTAINER_CLASS: u(container)}
        if marks is not None:
            props[M.COMMIT_MAX] = (0x0040, marks.to_bytes(8, "little"))
            props[M.CONTENT_COUNT] = i32(len(messages))
        super().__init__(ident, props)
        self.messages, self.children, self.opened = list(messages), list(children), 0

    def folders(self):
        return iter(self.children)

    def count(self):
        self.opened += 1
        return len(self.messages)

    def message(self, index):
        return self.messages[index]


class Archive:
    def __init__(self, root, password=0):
        self._root, self.password, self.closed = root, password, False

    def root(self):
        return self._root

    def store(self):
        return Node(1, {M.PASSWORD: i32(self.password)} if self.password else {})

    def close(self):
        self.closed = True


BASE = dt.datetime(2026, 3, 2, 9, 0, tzinfo=dt.timezone.utc)


def note(ident, subject, body="본문", modified=0, message_id=None, reads=None, **extra):
    props = {M.CLASS: u("IPM.Note"), M.SUBJECT: u(subject), M.BODY: u(body),
             M.MODIFIED: ft(BASE + dt.timedelta(minutes=modified)), M.SIZE: i32(len(body) * 2 + 100),
             M.MESSAGE_ID: u(message_id or f"<{ident}@example.com>"), M.SENDER_NAME: u("김철수"),
             M.SENDER_SMTP: u("kim@example.com"), M.DISPLAY_TO: u("이영희"), M.SENT: ft(BASE), **extra}
    return Message(ident, props, reads=reads)


class Fake:
    """A data file that changes between syncs: `version` moves its header."""

    def __init__(self, tmp_path: Path, messages, **folder):
        self.path = tmp_path / "Outlook.pst"
        self.path.write_bytes(b"!BDN" + b"\0" * 600)
        self.reads: list[int] = []
        self.inbox = Folder(100, "받은 편지함", [self.mark(m) for m in messages], **folder)
        self.subtree = Folder(50, "Top of Personal Folders", children=[self.inbox])
        self.root = Folder(10, "", children=[self.subtree])
        self.version, self.opened, self.password, self.locked, self.crypt = 1, 0, 0, False, "compressible"

    def mark(self, message):
        message.reads = self.reads
        return message

    def header(self, path):
        if self.locked:
            raise pst.Locked(pst.LOCKED)
        return {"kind": "unicode", "ost": False, "version": 23, "crypt": self.crypt, "size": 1000 + self.version,
                "token": f"t{self.version}"}

    def open(self, path):
        if self.locked:
            raise pst.Locked(pst.LOCKED)
        self.opened += 1
        archive = Archive(self.root, self.password)
        archive.store = lambda: Node(1, {M.PASSWORD: i32(self.password)} if self.password
                                     else {M.IPM_SUBTREE: (M.BINARY, b"\0" * 20 + (50).to_bytes(4, "little"))})
        return archive

    def sync(self, store, report=None, kinds=M.DEFAULT_KINDS):
        self.reads.clear()
        return M.sync(store, "mail", "Outlook.pst", self.path, kinds, report, opener=self.open, read_header=self.header)


def warehouse():
    con = duckdb.connect()
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA docs")
    con.execute("CREATE TABLE docs.files (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT, "
                "lines BIGINT, sha256 VARCHAR, has_private_key BOOLEAN)")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source VARCHAR, path VARCHAR, "
                "start_line BIGINT, end_line BIGINT, content VARCHAR)")
    return con


def loaded(store):
    con = warehouse()
    loader = ingest.Loader(con, store)
    loader.options["mail"] = {"name": "mail", "type": "folder"}
    M.load(con, loader, "mail", "Outlook.pst", M.store_paths(store, "mail", "Outlook.pst")[0])
    return con, loader


def texts(con):
    return con.execute("SELECT path, string_agg(content, '\n' ORDER BY chunk_id) FROM docs.chunks GROUP BY 1 "
                       "ORDER BY 1").fetchall()


@pytest.fixture
def store(tmp_path):
    return tmp_path / "mailstore"


def test_first_sync_indexes_mail_like_a_msg(tmp_path, store):
    secret = "password: hunter2secret"
    fake = Fake(tmp_path, [note(1, "회의록 공유", f"평문 본문\n{secret}"), note(2, "견적서", "가격 문의")])
    fake.inbox.messages[0]._attachments = [Node(9, {M.ATTACH_LONG: u("견적.pdf"), M.ATTACH_SIZE: i32(2 << 20)})]
    result = fake.sync(store)
    assert result["load"] and result["summary"]["mails"] == 2 and result["summary"]["new"] == 2
    con, loader = loaded(store)
    found = dict(texts(con))
    assert len(found) == 2
    first = next(text for path, text in found.items() if "회의록" in path)
    assert "폴더: 받은 편지함" in first and "평문 본문" in first and "hunter2secret" not in first
    assert "견적.pdf (2.0MB)" in first and "보낸 사람: 김철수 <kim@example.com>" in first
    paths = [p for p, in con.execute("SELECT path FROM docs.files ORDER BY 1").fetchall()]
    assert all(p.startswith("Outlook.pst/받은 편지함/2026-03-02 ") for p in paths), paths  # the top folder is left out
    table = loader.tables[0]["table"]
    assert con.execute(f"SELECT count(*), min(folder) FROM raw.{table}").fetchone() == (2, "받은 편지함")
    assert "비밀값 가림 (1통)" in result["notes"]
    assert loader.chunk_id == con.execute("SELECT max(chunk_id) FROM docs.chunks").fetchone()[0]


def test_an_unchanged_file_is_not_opened(tmp_path, store):
    fake = Fake(tmp_path, [note(1, "a")])
    first = fake.sync(store)
    again = fake.sync(store)
    assert fake.opened == 1 and again["summary"]["state"] == "unchanged" and again["token"] == first["token"]


def test_only_new_and_changed_mail_is_read_and_deleted_mail_goes(tmp_path, store):
    fake = Fake(tmp_path, [note(1, "a"), note(2, "b", "옛 본문"), note(3, "c")])
    fake.sync(store)
    fake.inbox.messages = [fake.mark(note(2, "b", "새 본문", modified=5)), fake.mark(note(3, "c")),
                           fake.mark(note(4, "d"))]
    fake.version += 1
    result = fake.sync(store)
    assert sorted(fake.reads) == [2, 4]
    counts = result["summary"]
    assert (counts["new"], counts["modified"], counts["deleted"], counts["mails"]) == (1, 1, 1, 3)
    con, _ = loaded(store)
    joined = "\n".join(text for _, text in texts(con))
    assert "새 본문" in joined and "옛 본문" not in joined
    assert not [p for p, in con.execute("SELECT path FROM docs.files").fetchall() if p.endswith("#1")]
    assert con.execute("SELECT count(*) FROM docs.chunks WHERE path LIKE '%#1'").fetchone() == (0,)


def test_a_folder_that_did_not_change_is_not_opened(tmp_path, store):
    fake = Fake(tmp_path, [note(1, "a")], marks=7)
    other = Folder(200, "보관", [fake.mark(note(5, "e"))], marks=3)
    fake.subtree.children.append(other)
    fake.sync(store)
    other.messages.append(fake.mark(note(6, "f")))
    other._props[M.COMMIT_MAX] = (0x0040, (4).to_bytes(8, "little"))
    fake.version += 1
    opened = fake.inbox.opened
    result = fake.sync(store)
    assert fake.inbox.opened == opened and fake.reads == [6]
    assert result["summary"]["mails"] == 3 and result["summary"]["skipped_folders"] == 1
    con, _ = loaded(store)
    assert con.execute("SELECT count(*) FROM docs.files").fetchone() == (3,)


def test_a_cancelled_sync_goes_on_where_it_stopped(tmp_path, store, monkeypatch):
    monkeypatch.setattr(M, "BATCH_ITEMS", 5)
    fake = Fake(tmp_path, [note(n, f"s{n}") for n in range(1, 31)])

    class Stop(BaseException):
        pass

    def report(event):
        if event["stage"] == "load" and len(fake.reads) >= 12:
            raise Stop

    monkeypatch.setattr(M, "REPORT_EVERY", 0)
    with pytest.raises(Stop):
        fake.sync(store, report)
    first = list(fake.reads)
    result = fake.sync(store)
    assert result["summary"]["mails"] == 30
    assert len(fake.reads) < 30 and not set(fake.reads) & set(first[:10])  # committed batches are not read again
    con, _ = loaded(store)
    assert con.execute("SELECT count(*), count(DISTINCT path) FROM docs.files").fetchone() == (30, 30)


def test_a_broken_mail_is_counted_and_not_retried(tmp_path, store):
    fake = Fake(tmp_path, [note(1, "a"), Message(2, {M.CLASS: u("IPM.Note")}, broken=True), note(3, "c")])
    result = fake.sync(store)
    assert result["summary"]["corrupt"] == 1 and result["summary"]["mails"] == 2
    assert f"{M.CORRUPT} 1통" in result["notes"]
    fake.version += 1
    fake.inbox.messages.append(fake.mark(note(4, "d")))
    again = fake.sync(store)
    assert fake.reads == [4] and again["summary"]["corrupt"] == 1


def test_a_mail_whose_header_cannot_be_read_keeps_what_was_read(tmp_path, store):
    fake = Fake(tmp_path, [note(1, "a"), note(2, "b")])
    fake.sync(store)
    fake.inbox.messages[1].props = lambda tags: (_ for _ in ()).throw(OSError("bad"))
    fake.version += 1
    result = fake.sync(store)
    assert result["summary"]["deleted"] == 0 and result["summary"]["corrupt"] == 1
    con, _ = loaded(store)
    assert con.execute("SELECT count(*) FROM docs.files").fetchone() == (2,)


def test_a_renumbered_file_is_said_and_read_again(tmp_path, store):
    fake = Fake(tmp_path, [note(n, f"s{n}") for n in range(1, 41)])
    fake.sync(store)
    fake.inbox.messages = [fake.mark(note(n, f"s{41 - n}", message_id=f"<{41 - n}@example.com>", modified=1))
                           for n in range(1, 41)]
    fake.version += 1
    result = fake.sync(store)
    assert M.RENUMBER_REASON in result["summary"]["reason"] and M.RENUMBER_REASON in result["notes"]
    assert len(fake.reads) == 40


def test_huge_body_and_bad_text_are_bounded(tmp_path, store, monkeypatch):
    monkeypatch.setattr(mail, "MAX_BODY_BYTES", 10_000)
    huge = note(1, "큰 메일", "가" * 50_000)
    odd = Message(2, {M.CLASS: u("IPM.Note"), M.SUBJECT: (M.STRING8, "한글 제목".encode("cp949")),
                      M.CODEPAGE: i32(949), M.BODY: (M.UNICODE, b"\xff\xfe\x00"), M.MODIFIED: ft(BASE)})
    fake = Fake(tmp_path, [huge, odd])
    result = fake.sync(store)
    assert result["summary"]["mails"] == 2 and f"{mail.CUT} (1통)" in result["notes"]
    con, _ = loaded(store)
    joined = "\n".join(text for _, text in texts(con))
    assert "한글 제목" in joined and joined.count("가") <= 5_000


def test_calendar_contacts_and_tasks_are_left_out_by_default(tmp_path, store):
    fake = Fake(tmp_path, [note(1, "메일")])
    calendar = Folder(300, "일정", [fake.mark(Message(7, {M.CLASS: u("IPM.Appointment"), M.SUBJECT: u("회의")}))],
                      container="IPF.Appointment")
    fake.subtree.children.append(calendar)
    fake.inbox.messages.append(fake.mark(Message(8, {M.CLASS: u("IPM.Contact"), M.SUBJECT: u("연락처")})))
    result = fake.sync(store)
    assert result["summary"]["mails"] == 1 and calendar.opened == 0
    fake.version += 1
    assert fake.sync(store, kinds=("mail", "calendar"))["summary"]["mails"] == 2  # a setting takes them in


def test_locked_encrypted_and_password_files(tmp_path, store):
    fake = Fake(tmp_path, [note(1, "a")])
    fake.sync(store)
    fake.locked = True
    held = fake.sync(store)
    assert held["load"] and pst.LOCKED in held["notes"] and held["summary"]["state"] == "locked"
    con, _ = loaded(store)
    assert con.execute("SELECT count(*) FROM docs.files").fetchone() == (1,)  # still answered from
    fake.locked, fake.version, fake.password = False, fake.version + 1, 0x1234
    refused = fake.sync(store)
    assert not refused["load"] and refused["notes"] == [M.PASSWORD_REASON]
    assert not M.store_paths(store, "mail", "Outlook.pst")[0].exists()  # nothing of it stays answerable
    fake.password, fake.crypt = 0, "wip"
    assert fake.sync(store)["notes"] == [M.WIP_REASON]


def test_compressed_rtf_and_its_text():
    def compress(raw: bytes) -> bytes:  # literals only, then the end marker
        body, at = bytearray(), len(M.PREBUF)
        for start in range(0, len(raw), 8):
            piece = raw[start:start + 8]
            body.append(0)
            body += piece
            at = (at + len(piece)) % 4096
        body += bytes([1]) + (at << 4).to_bytes(2, "big")
        return (len(body) + 12).to_bytes(4, "little") + len(raw).to_bytes(4, "little") + b"LZFu" + b"\0" * 4 + body

    assert len(M.PREBUF) == 207
    rtf = (rb"{\rtf1\ansi\ansicpg949{\fonttbl{\f0 Gulim;}}\pard \'c7\'d1\'b1\'db " + b"\\u" + b"54620?"
           rb"\par next\tab end}")
    assert M.unrtf_compressed(compress(rtf), 10_000) == rtf
    text, html = M.rtf_text(rtf)
    assert not html and text.startswith("한글 한") and "next\tend" in text and "Gulim" not in text
    wrapped = (rb"{\rtf1\ansi\fromhtml1 {\*\htmltag19 <p>}\htmlrtf {\b x}\htmlrtf0 hello"
               rb"{\*\htmltag244 </p>}}")
    text, html = M.rtf_text(wrapped)
    assert html and text == "<p>hello</p>"
    with pytest.raises(ValueError):
        M.unrtf_compressed(b"\0" * 16, 100)


def test_an_rtf_only_mail_is_read(tmp_path, store):
    rtf = rb"{\rtf1\ansi\ansicpg1252\pard RTF only body\par}"
    stored = (len(rtf) + 12).to_bytes(4, "little") + len(rtf).to_bytes(4, "little") + b"MELA" + b"\0" * 4 + rtf
    message = note(1, "rtf")
    del message._props[M.BODY]
    message._props[M.RTF] = (M.BINARY, stored)
    fake = Fake(tmp_path, [message])
    fake.sync(store)
    con, _ = loaded(store)
    assert "RTF only body" in texts(con)[0][1]


def test_header_of_a_real_file_layout(tmp_path):
    head = bytearray(564)
    head[:4], head[8:10], head[10:12] = b"!BDN", b"SM", (23).to_bytes(2, "little")
    head[513] = 1
    (tmp_path / "u.pst").write_bytes(bytes(head) + b"\0" * 100)
    found = pst.header(tmp_path / "u.pst")
    assert (found["kind"], found["crypt"], found["ost"]) == ("unicode", "compressible", False)
    head[10:12], head[461] = (14).to_bytes(2, "little"), 0x10
    (tmp_path / "a.ost").write_bytes(bytes(head[:512]))
    assert pst.header(tmp_path / "a.ost")["crypt"] == "wip"
    (tmp_path / "logic.pst").write_bytes(b"\x00preset" * 100)  # another program's .pst
    with pytest.raises(pst.Unreadable, match="형식이 아닙니다"):
        pst.header(tmp_path / "logic.pst")


def test_the_real_library_is_isolated_and_refuses_what_is_not_outlook(tmp_path):
    pytest.importorskip("pypff")
    (tmp_path / "x.pst").write_bytes(b"!BDN" + b"\x01" * 600)
    with pytest.raises(pst.Unreadable):
        pst.open_archive(tmp_path / "x.pst")
    assert pst.version()


def test_a_registered_data_file_in_a_build(tmp_path, monkeypatch):
    """The whole build: registered by its path, read into the warehouse, kept apart from other
    sources in a narrowed copy, and gone with its source."""
    fake = Fake(tmp_path, [note(1, "분기 실적 메일", "매출 보고 secretmailword")])
    monkeypatch.setattr(pst, "header", fake.header)
    monkeypatch.setattr(pst, "open_archive", fake.open)
    monkeypatch.setattr(M.pst, "header", fake.header)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# 문서\n", encoding="utf-8")
    (tmp_path / "proj").mkdir()
    project = Project(tmp_path / "proj")
    project.init()
    entry = sources.add(project, str(fake.path))
    assert entry == {"name": "outlook", "type": "folder", "path": str(tmp_path.resolve()), "file": "Outlook.pst"}
    sources.add(project, str(tmp_path / "docs"))
    events = []
    build_warehouse(project, pull=False, strict=False, progress=events.append)
    rows = run_query(project.warehouse, "SELECT source, count(*) FROM docs.files GROUP BY 1 ORDER BY 1", 10)["rows"]
    assert rows == [["docs", 1], ["outlook", 1]]
    assert any(e.get("unit") == "folder" for e in events)
    assert any("폴더 2/2 · 메일 1건 새로" in str(e.get("name")) for e in events if e["stage"] == "item")
    narrow = scoped.narrowed(project, ["docs"])
    assert run_query(narrow.warehouse, "SELECT count(*) FROM docs.chunks WHERE content LIKE '%secretmailword%'",
                     10)["rows"] == [[0]]
    summary = M.summary_of(M.store_paths(project.root / M.STORE_DIR, "outlook", "Outlook.pst")[1])
    assert summary["mails"] == 1 and summary["state"] == "synced"
    before = fake.opened
    build_warehouse(project, pull=False, strict=False, progress=None)  # nothing changed: not opened
    assert fake.opened == before
    sources.remove(project, "outlook")
    assert not list((project.root / M.STORE_DIR).iterdir())


def test_a_data_file_inside_a_folder_is_listed_not_read(tmp_path):
    (tmp_path / "old.pst").write_bytes(b"!BDN")
    con = warehouse()
    loader = ingest.Loader(con, tmp_path)
    loader.options["s"] = {"name": "s", "type": "folder"}
    loader.mailbox_dir = tmp_path / "store"
    loader.file("s", tmp_path / "old.pst", "old.pst", set())
    assert [s["reason"] for s in loader.skipped] == [mail.ARCHIVE_REASON]


def test_header_walk_cost_of_the_sync_itself(tmp_path, store, monkeypatch):
    """What askdb adds to libpff on a walk where nothing changed: well under a second a 10,000."""
    fake = Fake(tmp_path, [note(n, f"s{n}", "x") for n in range(1, 10_001)])
    fake.sync(store)
    fake.version += 1
    began = time.monotonic()
    result = fake.sync(store)
    spent = time.monotonic() - began
    assert result["summary"]["walked"] == 10_000 and fake.reads == []
    assert spent < 10, spent


def test_register_through_the_api_with_size_and_estimate(tmp_path):
    from test_web import client, post

    head = bytearray(564)
    head[:4], head[8:10], head[10:12], head[513] = b"!BDN", b"SM", (23).to_bytes(2, "little"), 1
    (tmp_path / "mail").mkdir()
    box = tmp_path / "mail" / "보관 메일.pst"
    box.write_bytes(bytes(head) + b"\0" * 5000)
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "p"}).status_code == 201
        found = post(c, "/api/projects/p/sources/mailbox-check", {"target": str(box)}).json()
        assert found["size"] == 5564 and found["estimate"][0] <= found["estimate"][1]
        assert found.get("problem") in (None, pst.MISSING)
        assert post(c, "/api/projects/p/sources/mailbox-check", {"target": str(tmp_path / "mail")}).status_code == 400
        added = post(c, "/api/projects/p/sources", {"type": "folder", "target": str(box)}).json()["source"]
        assert added["file"] == "보관 메일.pst" and added["path"] == str((tmp_path / "mail").resolve())
        listed = c.get("/api/projects/p").json()["sources"]
        assert listed[0]["file"] == "보관 메일.pst" and listed[0]["mailbox"] is None  # not synced yet
        assert listed[0]["mail_index"]["indexed"] == 0


def test_the_screen_registers_and_shows_a_data_file():
    js = (Path(mail.__file__).parent / "static" / "sources.js").read_text(encoding="utf-8")
    assert "/sources/mailbox-check" in js and "폴더 또는 Outlook 데이터 파일" in js and "[파일 선택…]" in js
    assert 'now.unit === "folder"' in js and "건 새로" in js  # 폴더 n/m · 메일 x건 새로
    for word in ("폴더 ", "읽기 기록 ", "검색 데이터 ", "새로 ", "삭제 ", "마지막 동기화 "):
        assert f"`{word}$" in js, word
    assert ".pst/.ost는 읽지 않습니다" not in js


def test_a_damaged_store_is_read_again(tmp_path, store):
    fake = Fake(tmp_path, [note(1, "a")])
    fake.sync(store)
    path = M.store_paths(store, "mail", "Outlook.pst")[0]
    path.write_bytes(b"not a database" * 100)
    result = fake.sync(store)
    assert result["load"] and result["summary"]["new"] == 1


def test_diagnostics_say_counts_and_times_but_no_mail(tmp_path, monkeypatch):
    fake = Fake(tmp_path, [note(1, "비밀 제목", "비밀 본문")], marks=3)
    monkeypatch.setattr(pst, "header", fake.header)
    lines = []
    assert M.diagnose(fake.path, out=lines.append, opener=fake.open) == 0
    text = "\n".join(lines)
    assert "libpff-python" in text and "10만 통당" in text and "메일 1통" in text and "1/2" in text
    assert "비밀" not in text and "받은 편지함" not in text  # names only with --names
    lines.clear()
    M.diagnose(fake.path, names=True, out=lines.append, opener=fake.open)
    assert "받은 편지함" in "\n".join(lines) and "비밀" not in "\n".join(lines)
