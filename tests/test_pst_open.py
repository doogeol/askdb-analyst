"""Opening an Outlook data file while Outlook may hold it (pst_open.py), and what a sync does then.

The Windows calls are stood in for (`win=`, `opener=`, errors with `winerror`): these run on any OS,
and nothing here has run against a real Outlook on Windows.
"""
import datetime as dt
import io
import re
from pathlib import Path

import pytest

from askdb import isolate, mailbox, pst, pst_open as PO
from test_pst import BASE, Fake, Folder, ft, loaded, note

M = mailbox


def refused(code, errno_=13):
    exc = PermissionError(errno_, "Permission denied")
    exc.winerror = code
    return exc


class Win:
    """The Windows calls: `shared` is what open_shared gives or raises; `calls` records them."""

    def __init__(self, shared=None, attributes=0, writer=False, backup=False):
        self.shared, self.attrs, self.writer, self.backup = shared, attributes, writer, backup
        self.calls = []

    def open_shared(self, path, backup):
        self.calls.append(("shared", backup))
        if isinstance(self.shared, BaseException):
            raise self.shared
        return self.shared or io.BytesIO(b"!BDN")

    def writer_present(self, path):
        self.calls.append(("writer",))
        return self.writer

    def attributes(self, path):
        self.calls.append(("attributes",))
        return self.attrs

    def backup_privilege(self):
        return self.backup


def opener_raising(exc):
    def opener(path, mode):
        raise exc
    return opener


# --- the layers -------------------------------------------------------------------------------

def test_python_open_comes_first_and_says_whether_outlook_writes(tmp_path):
    path = tmp_path / "a.pst"
    path.write_bytes(b"!BDN")
    win = Win(writer=True)
    opened = PO.open_read(path, win=win, windows=True)
    assert opened.how == "open" and opened.live and opened.handle.read() == b"!BDN"
    assert ("shared", False) not in win.calls
    opened.handle.close()


@pytest.mark.parametrize("code", [5, 32, 33])
def test_a_refused_python_open_tries_the_shared_create_file(code):
    shared = io.BytesIO(b"!BDN")
    win = Win(shared=shared)
    opened = PO.open_read("C:\\x.pst", opener=opener_raising(refused(code)), win=win, windows=True)
    assert opened.handle is shared and opened.how == "shared" and opened.live
    assert win.calls == [("shared", False)]


def test_backup_semantics_only_with_the_privilege_already_held():
    win = Win(backup=True)
    PO.open_read("C:\\x.pst", opener=opener_raising(refused(5)), win=win, windows=True)
    assert win.calls == [("shared", True)]


@pytest.mark.parametrize("code", [32, 33])
def test_a_sharing_violation_at_both_layers_says_outlook_holds_it(code):
    win = Win(shared=refused(code))
    with pytest.raises(PO.Locked) as caught:
        PO.open_read("C:\\Users\\me\\Documents\\Outlook Files\\me.pst", opener=opener_raising(refused(code)),
                     win=win, windows=True)
    exc = caught.value
    assert str(exc) == PO.SHARING and not isinstance(exc, PO.Denied)
    assert exc.detail == f"Windows 오류 {code} · C:\\Users\\me\\Documents\\Outlook Files\\me.pst"


def test_access_denied_says_windows_permission():
    win = Win(shared=refused(5))
    with pytest.raises(PO.Denied) as caught:
        PO.open_read("C:/data/me.pst", opener=opener_raising(refused(5)), win=win, windows=True)
    assert str(caught.value) == PO.ACCESS
    assert caught.value.detail == "Windows 오류 5 · C:\\data\\me.pst"  # the way Windows writes it


@pytest.mark.parametrize("attribute", [PO.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, PO.FILE_ATTRIBUTE_OFFLINE,
                                       PO.FILE_ATTRIBUTE_RECALL_ON_OPEN])
def test_a_onedrive_placeholder_is_named(attribute):
    win = Win(shared=refused(5), attributes=attribute | 0x20)
    with pytest.raises(PO.Denied) as caught:
        PO.open_read("C:\\OneDrive\\me.pst", opener=opener_raising(refused(5)), win=win, windows=True)
    assert str(caught.value).startswith("파일이 아직 PC에 내려받아지지 않았습니다")


def test_the_shared_layer_failing_otherwise_keeps_the_first_cause():
    win = Win(shared=OSError(2, "gone"))
    with pytest.raises(PO.Locked) as caught:
        PO.open_read("C:\\x.pst", opener=opener_raising(refused(32)), win=win, windows=True)
    assert str(caught.value) == PO.SHARING


def test_off_windows_a_permission_error_is_said_in_korean():
    with pytest.raises(PO.Denied) as caught:
        PO.open_read("/Users/me/me.pst", opener=opener_raising(PermissionError(13, "Permission denied")),
                     windows=False)
    assert str(caught.value) == PO.NO_PERMISSION and caught.value.detail == "오류 번호 13 · /Users/me/me.pst"


def test_other_windows_errors_never_reach_the_shared_layer():
    win = Win()
    with pytest.raises(PO.Denied):
        PO.open_read("C:\\x.pst", opener=opener_raising(refused(1314)), win=win, windows=True)
    assert ("shared", False) not in win.calls


def test_a_missing_file_stays_an_os_error():
    with pytest.raises(FileNotFoundError):
        PO.open_read("/nowhere/x.pst", windows=False)


def test_long_paths_get_the_prefix_and_are_shown_without_it():
    assert PO.long_path("\\\\server\\share\\a.pst") == "\\\\?\\UNC\\server\\share\\a.pst"
    assert PO.long_path("\\\\?\\C:\\a.pst") == "\\\\?\\C:\\a.pst"
    assert PO.shown_path("\\\\?\\C:\\a.pst", True) == "C:\\a.pst"
    assert PO.shown_path("\\\\?\\UNC\\server\\share\\a.pst", True) == "\\\\server\\share\\a.pst"


def test_the_header_uses_the_layered_open(tmp_path, monkeypatch):
    path = tmp_path / "a.pst"
    head = bytearray(b"!BDN" + b"\0" * 600)
    head[10:12] = (23).to_bytes(2, "little")
    path.write_bytes(bytes(head))
    calls = []
    real = PO.open_read

    def spy(p, *args, **kwargs):
        calls.append(p)
        return real(p, *args, **kwargs)

    monkeypatch.setattr(PO, "open_read", spy)
    found = pst.header(path)
    assert calls == [path] and found["mtime"] == path.stat().st_mtime_ns and found["live"] is False
    monkeypatch.setattr(PO, "open_read", lambda p, *a, **k: (_ for _ in ()).throw(PO.Locked(PO.SHARING, 32, "C:\\a")))
    with pytest.raises(pst.Locked):
        pst.header(path)


# --- the sync -----------------------------------------------------------------------------------

def locked_fake(tmp_path, exc):
    fake = Fake(tmp_path, [note(1, "a")])
    fake.sync(tmp_path / "store")
    calls = {"n": 0}

    def header(path):
        calls["n"] += 1
        raise exc

    fake.header = header
    return fake, calls


def test_a_locked_file_is_skipped_not_an_error_and_tried_again(tmp_path):
    store = tmp_path / "store"
    fake, calls = locked_fake(tmp_path, PO.Locked(PO.SHARING, 32, "C:\\me.pst", True))
    held = fake.sync(store)
    assert held["load"] and held["summary"]["state"] == "locked"
    assert held["summary"]["reason"] == f"{PO.SKIPPED} · {PO.SHARING}"
    assert held["summary"]["detail"] == "Windows 오류 32 · C:\\me.pst"
    assert PO.SKIPPED in held["notes"] and PO.SHARING in held["notes"]
    con, _ = loaded(store)
    assert con.execute("SELECT count(*) FROM docs.files").fetchone() == (1,)  # previous data stays
    fake.sync(store)
    assert calls["n"] == 2  # never remembered as unreadable: every sync tries again
    assert ".pst" not in isolate.RISKY and ".ost" not in isolate.RISKY  # nor by the unreadable-file memory


def test_access_denied_keeps_the_data_and_says_why(tmp_path):
    store = tmp_path / "store"
    fake, _ = locked_fake(tmp_path, PO.Denied(PO.ACCESS, 5, "C:\\me.pst", True))
    held = fake.sync(store)
    assert held["load"] and held["summary"]["state"] == "denied" and held["summary"]["reason"] == PO.ACCESS


def test_a_file_outlook_writes_is_read_and_marked(tmp_path):
    store = tmp_path / "store"
    fake = Fake(tmp_path, [note(1, "a")])
    header = fake.header
    fake.header = lambda path: {**header(path), "live": True}
    result = fake.sync(store)
    assert result["summary"]["live"] and PO.LIVE in result["notes"] and PO.LIVE in result["summary"]["reason"]


def test_a_missing_file_is_said_in_korean(tmp_path):
    store = tmp_path / "store"
    result = M.sync(store, "mail", "x.pst", tmp_path / "none.pst")
    assert result["summary"]["reason"].startswith("파일을 찾을 수 없습니다")


RAW = re.compile(r"Permission denied|PermissionError|\[Errno|\[WinError|Access is denied")


def test_no_raw_permission_text_reaches_the_summary(tmp_path, monkeypatch):
    path = tmp_path / "me.pst"
    path.write_bytes(b"!BDN" + b"\0" * 600)
    store = tmp_path / "store"

    def deny(p, mode="rb"):
        raise PermissionError(13, "Permission denied", str(p))

    real = PO.open_read
    monkeypatch.setattr(PO, "open_read", lambda p, *a, **k: real(p, opener=deny, windows=False))
    result = M.sync(store, "mail", "me.pst", path)
    text = " ".join([*result["notes"], str(result["summary"]["reason"])])
    assert not RAW.search(text) and result["summary"]["state"] == "denied"


def test_no_raw_permission_text_in_the_code_that_reaches_the_ui():
    root = Path(__file__).parent.parent / "askdb"
    for name in ("pst.py", "pst_open.py", "mailbox.py", "outlook_live.py"):
        source = (root / name).read_text(encoding="utf-8")
        strings = re.findall(r'"([^"\n]*)"', source)
        assert not [s for s in strings if RAW.search(s)], name


# --- the snapshot copy: explicit, small files only ----------------------------------------------

def test_a_copy_is_never_made_above_the_ceiling(tmp_path, monkeypatch):
    monkeypatch.setattr(PO, "COPY_CEILING", 100)
    path = tmp_path / "big.pst"
    path.write_bytes(b"!BDN" + b"\0" * 200)
    assert not PO.copy_allowed(path.stat().st_size)
    with pytest.raises(PO.CopyRefused) as caught:
        PO.snapshot(path, tmp_path / "copy" / "a.pst", windows=False)
    assert "이하의 파일만" in str(caught.value) and not (tmp_path / "copy" / "a.pst").exists()
    assert not PO.copy_allowed(21 << 30)  # a 20 GB file is never copied


def test_a_copy_needs_free_space(tmp_path):
    path = tmp_path / "a.pst"
    path.write_bytes(b"!BDN" + b"\0" * 2000)
    with pytest.raises(PO.CopyRefused) as caught:
        PO.snapshot(path, tmp_path / "copy" / "a.pst", windows=False, free=lambda folder: 10)
    assert str(caught.value).startswith("사본을 만들 공간이 없습니다")


class Moving(io.BytesIO):
    """A file whose header changes while it is copied, `changes` times."""

    def __init__(self, data, changes):
        super().__init__(data)
        self.changes, self.reads = changes, 0

    def read(self, n=-1):
        block = super().read(n)
        if n == PO.COPY_CHUNK and block and self.changes:
            self.changes -= 1
            here = self.tell()
            self.seek(4)
            super().write(bytes([self.changes + 1]))
            self.seek(here)
        return block

    def fileno(self):
        return 0


def snap(tmp_path, changes, monkeypatch):
    monkeypatch.setattr(PO.os, "fstat", lambda fd: type("S", (), {"st_size": 3000})())
    data = Moving(b"!BDN" + b"\0" * 2996, changes)
    monkeypatch.setattr(PO, "open_read", lambda *a, **k: PO.Opened(data, "shared", True))
    return PO.snapshot("C:\\a.pst", tmp_path / "copy" / "a.pst", free=lambda folder: 1 << 40)


def test_a_copy_whose_header_moved_is_made_again_once(tmp_path, monkeypatch):
    done = snap(tmp_path, 1, monkeypatch)
    assert done.read_bytes()[:4] == b"!BDN" and done.stat().st_size == 3000


def test_a_copy_that_keeps_moving_is_given_up_and_removed(tmp_path, monkeypatch):
    with pytest.raises(PO.CopyRefused) as caught:
        snap(tmp_path, 5, monkeypatch)
    assert str(caught.value) == PO.COPY_UNSTEADY and not (tmp_path / "copy" / "a.pst").exists()


def test_a_cancelled_copy_leaves_nothing(tmp_path):
    path = tmp_path / "a.pst"
    path.write_bytes(b"!BDN" + b"\0" * 2000)
    with pytest.raises(PO.CopyRefused):
        PO.snapshot(path, tmp_path / "copy" / "a.pst", windows=False, cancelled=lambda: True)
    assert not (tmp_path / "copy" / "a.pst").exists()


def test_the_sync_copies_only_when_asked_and_deletes_the_copy(tmp_path, monkeypatch):
    store = tmp_path / "mailstore"
    fake = Fake(tmp_path, [note(1, "a")])
    header = fake.header
    fake.header = lambda path: {**header(path), "live": True}
    opened = []
    real_open = fake.open
    fake.open = lambda path: (opened.append(Path(path)), real_open(path))[1]
    fake.sync(store)
    assert opened == [fake.path]  # not asked: the file itself
    fake.version += 1
    made = []
    real = PO.snapshot

    def spy(path, dest, **kwargs):
        made.append(dest)
        return real(path, dest, windows=False, **kwargs)

    monkeypatch.setattr(PO, "snapshot", spy)
    result = M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header, copy=True)
    assert opened[-1] == made[0] and made[0].parent == tmp_path / M.COPY_DIR
    assert not made[0].exists() and result["summary"]["state"] == "synced"  # deleted after the sync
    fake.version += 1
    small = PO.COPY_CEILING
    monkeypatch.setattr(PO, "COPY_CEILING", 10)  # 1000+ bytes: over the ceiling, read in place
    M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header, copy=True)
    assert len(made) == 1 and opened[-1] == fake.path
    monkeypatch.setattr(PO, "COPY_CEILING", small)


# --- big files: folders, a period, resuming, bounded batches ------------------------------------

def dated(ident, subject, days_ago):
    message = note(ident, subject)
    message._props[M.DELIVERED] = ft(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago))
    return message


def test_a_period_leaves_old_mail_out(tmp_path):
    store = tmp_path / "store"
    fake = Fake(tmp_path, [dated(1, "새 메일", 10), dated(2, "옛 메일", 800)])
    result = M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header,
                    scope={"months": 12})
    assert result["summary"]["mails"] == 1 and fake.reads == [1]
    fake.version += 1  # the whole file again: the old one comes in
    assert M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header,
                  scope={})["summary"]["mails"] == 2


def test_since_a_date():
    assert M.since_ticks({"since": "2026-01-01"}) == int(
        (dt.datetime(2026, 1, 1).astimezone() - dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)
         ).total_seconds()) * 10_000_000
    assert M.since_ticks({"months": 12}, dt.date(2026, 12, 16)) == M.since_ticks({"since": "2025-12-01"})
    assert M.since_ticks({"since": "nonsense"}) is None and M.since_ticks(None) is None


def test_picked_folders_and_no_trash(tmp_path):
    store = tmp_path / "store"
    fake = Fake(tmp_path, [note(1, "받은 메일")])
    sent = Folder(200, "보낸 편지함", [fake.mark(note(2, "보낸 메일"))])
    deleted = Folder(300, "지운 편지함", [fake.mark(note(3, "지운 메일"))])
    fake.subtree.children += [sent, deleted]
    result = M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header,
                    scope={"folders": ["받은 편지함"]})
    assert result["summary"]["mails"] == 1 and sent.opened == 0 and deleted.opened == 0
    fake.version += 1
    result = M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header,
                    scope={"skip_trash": True})
    assert result["summary"]["mails"] == 2 and deleted.opened == 0
    assert M.in_scope("받은 편지함/프로젝트", {"folders": ["받은 편지함"]})
    assert not M.in_scope("받은 편지함2", {"folders": ["받은 편지함"]})


def test_a_big_file_reads_the_last_12_months_without_trash_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "BIG_BYTES", 500)
    store = tmp_path / "store"
    fake = Fake(tmp_path, [dated(1, "새", 5), dated(2, "옛", 900)])
    fake.subtree.children.append(Folder(300, "Deleted Items", [fake.mark(dated(3, "지움", 5))]))
    result = fake.sync(store)
    assert result["summary"]["mails"] == 1 and result["summary"]["scope"]["months"] == 12
    assert M.default_scope(400) is None  # a small file is read whole


def test_a_new_scope_walks_the_folders_again(tmp_path):
    store = tmp_path / "store"
    fake = Fake(tmp_path, [dated(1, "새", 5), dated(2, "옛", 900)], marks=7)
    M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header, scope={"months": 12})
    opened = fake.inbox.opened
    again = M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header,
                   scope={"months": 12})
    assert again["summary"]["state"] == "unchanged" and fake.inbox.opened == opened
    wider = M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header,
                   scope={"months": 60})
    assert wider["summary"]["mails"] == 2  # same header, but the period changed


def test_the_fingerprint_is_header_size_and_mtime(tmp_path):
    store = tmp_path / "store"
    fake = Fake(tmp_path, [note(1, "a")])
    stamp = {"mtime": 1}
    header = fake.header
    fake.header = lambda path: {**header(path), **stamp}
    fake.sync(store)
    opened = fake.opened
    fake.sync(store)
    assert fake.opened == opened
    stamp["mtime"] = 2
    fake.sync(store)
    assert fake.opened == opened + 1


def test_an_interrupted_walk_resumes_after_the_last_finished_folder(tmp_path, monkeypatch):
    store = tmp_path / "store"
    fake = Fake(tmp_path, [note(1, "a"), note(2, "b")])
    second = Folder(200, "보관", [fake.mark(note(n, f"s{n}")) for n in range(10, 15)])
    fake.subtree.children.append(second)

    class Stop(BaseException):
        pass

    real = M.Walk.folder

    def folder(self, number, total, ident, *rest):
        if ident == 100:  # 보관 (listed first) is finished, then the walk stops
            raise Stop
        return real(self, number, total, ident, *rest)

    monkeypatch.setattr(M.Walk, "folder", folder)
    with pytest.raises(Stop):
        fake.sync(store)
    monkeypatch.setattr(M.Walk, "folder", real)
    assert second.opened == 1 and fake.inbox.opened == 0
    result = fake.sync(store)
    assert second.opened == 1 and fake.inbox.opened == 1 and result["summary"]["resumed_folders"] == 2  # the top folder and 보관
    assert result["summary"]["mails"] == 7


def test_a_cancel_between_folders_keeps_what_was_committed(tmp_path):
    store = tmp_path / "store"
    fake = Fake(tmp_path, [note(1, "a")])
    stop = {"now": False}
    result = M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header,
                    cancelled=lambda: stop["now"])
    stop["now"] = True
    fake.version += 1
    result = M.sync(store, "mail", "Outlook.pst", fake.path, opener=fake.open, read_header=fake.header,
                    cancelled=lambda: stop["now"])
    assert result["summary"]["state"] == "cancelled" and result["load"]


def test_batches_stay_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "BATCH_ITEMS", 7)
    store = tmp_path / "store"
    fake = Fake(tmp_path, [note(n, f"s{n}") for n in range(1, 40)])
    sizes = []
    real = M.Walk.flush

    def flush(self):
        real(self)
        sizes[:] = self.batches

    monkeypatch.setattr(M.Walk, "flush", flush)
    assert fake.sync(store)["summary"]["mails"] == 39
    assert sizes and max(sizes) <= 7 and sum(sizes) == 39


# --- the API ----------------------------------------------------------------------------------------

def test_check_lists_folders_and_a_big_file_asks_for_a_scope(tmp_path, monkeypatch):
    from test_web import client, post

    monkeypatch.setattr(M, "BIG_BYTES", 1000)
    (tmp_path / "mail").mkdir()
    fake = Fake(tmp_path / "mail", [note(1, "a"), note(2, "b")])
    fake.subtree.children.append(Folder(300, "지운 편지함", [note(3, "c")]))
    monkeypatch.setattr(pst, "header", fake.header)
    monkeypatch.setattr(pst, "open_archive", fake.open)
    monkeypatch.setattr(pst, "version", lambda: "test")
    fake.path.write_bytes(b"!BDN" + b"\0" * 3000)
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "p"}).status_code == 201
        found = post(c, "/api/projects/p/sources/mailbox-check", {"target": str(fake.path)}).json()
        assert found["big"] and found["big_note"].startswith("이 파일은 2.9KB입니다. 전체를 읽으면 시간이 오래 걸립니다")
        assert found["total"] == 3 and {f["path"]: f["trash"] for f in found["folders"]} == {
            "최상위": False, "받은 편지함": False, "지운 편지함": True}
        assert found["picked"]["mails"] == 2 and not found["copy_allowed"] is False
        added = post(c, "/api/projects/p/sources", {"type": "folder", "target": str(fake.path),
                                                     "mail_scope": {"folders": ["받은 편지함"], "months": 6}}).json()
        assert added["source"]["mail_scope"] == {"folders": ["받은 편지함"], "months": 6, "since": None,
                                                 "skip_trash": False}
        changed = post(c, f"/api/projects/p/sources/{added['source']['name']}/mail-scope", {"mail_scope": {"months": 24}}, "PUT")
        assert changed.status_code == 200, changed.json()
        assert changed.json()["source"]["mail_scope"]["months"] == 24
        monkeypatch.setattr(PO, "COPY_CEILING", 10)
        refused = post(c, f"/api/projects/p/sources/{added['source']['name']}/mail-scope", {"mail_scope": {}, "mail_copy": True}, "PUT")
        assert refused.status_code == 400 and "이하의 파일만" in refused.json()["error"]


def test_check_says_a_lock_with_its_detail(tmp_path, monkeypatch):
    from test_web import client, post

    box = tmp_path / "me.pst"
    box.write_bytes(b"!BDN" + b"\0" * 600)

    def header(path):
        raise PO.Locked(PO.SHARING, 32, "C:\\Users\\me\\me.pst", True)

    monkeypatch.setattr(pst, "header", header)
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "p"}).status_code == 201
        found = post(c, "/api/projects/p/sources/mailbox-check", {"target": str(box)}).json()
        assert found["locked"] and found["problem"] == PO.SHARING
        assert found["detail"] == "Windows 오류 32 · C:\\Users\\me\\me.pst" and "folders" not in found


def test_pst_since_local_midnight_includes_the_first_message(tmp_path):
    today = dt.datetime(2026, 12, 16)
    before, first = note(1, "어제"), note(2, "오늘")
    before._props[mailbox.DELIVERED] = ft((today - dt.timedelta(seconds=1)).astimezone())
    first._props[mailbox.DELIVERED] = ft(today.astimezone())
    archive = Fake(tmp_path, [before, first])
    result = mailbox.sync(tmp_path / "store", "mail", "Outlook.pst", archive.path, opener=archive.open,
                          read_header=archive.header, scope={"since": today.date().isoformat()})
    assert result["summary"]["mails"] == 1 and archive.reads == [2]


def test_interrupted_pst_format_upgrade_still_rereads_the_pending_folder(tmp_path, monkeypatch):
    archive = Fake(tmp_path, [note(1, "받은 메일")], marks=7)
    store = tmp_path / "store"
    with monkeypatch.context() as patch:
        patch.setattr(mailbox, "FORMAT", 1)
        assert archive.sync(store)["summary"]["new"] == 1
    stopped = mailbox.sync(store, "mail", "Outlook.pst", archive.path, opener=archive.open,
                           read_header=archive.header, cancelled=lambda: True)
    assert stopped["summary"]["state"] == "cancelled"
    assert archive.sync(store)["summary"]["modified"] == 1
    assert archive.reads == [1]
