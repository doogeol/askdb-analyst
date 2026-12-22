"""No single document can stop, stall or crash a sync: Office, PDF, Hancom and mail files are
checked and parsed by a worker process that is killed when it does not answer (askdb.isolate)."""
import errno
import io
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

from askdb import extract, ingest, isolate, model
from askdb.config import Project
from askdb.db import run_query

NOISE = bytes(range(256)) * 40
OLE = extract.OLE
posix_only = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO stands for a file whose open blocks")


def zipped(files: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def docx(text: str) -> bytes:
    return zipped({"[Content_Types].xml": "<Types/>",
                   "word/document.xml": f"<w:document><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"})


ENCRYPTED_OOXML = OLE + bytes(600) + "EncryptedPackage".encode("utf-16-le") + "\x06DataSpaces".encode("utf-16-le") + bytes(100)
DRM_PDF = (b"%PDF-1.6\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n"
           b"<< /Root 1 0 R /Encrypt << /Filter /FOPN_foweb /V 2 /Length 128 >> >>\n%%EOF\n")
DRM_PDF_REF = (b"%PDF-1.6\n15 0 obj\n<< /Filter /Other >>\nendobj\n5 0 obj\n<< /Filter /MarkAnyDRM /V 4 >>\nendobj\n"
               b"trailer\n<< /Root 1 0 R /Encrypt 5 0 R >>\n%%EOF\n")
PASSWORD_PDF = b"%PDF-1.6\ntrailer\n<< /Encrypt << /Filter /Standard /V 2 /R 3 >> >>\n%%EOF\n"


# --- what an error, an attribute or a header says -----------------------------------------------

def windows_error(code: int, number: int = errno.EACCES) -> OSError:
    exc = PermissionError(number, "denied")
    exc.winerror = code
    return exc


@pytest.mark.parametrize("exc,kind", [
    (windows_error(32), isolate.BUSY), (windows_error(33), isolate.BUSY), (windows_error(5), isolate.SECURED),
    (windows_error(362, errno.EIO), isolate.CLOUD), (windows_error(1920), isolate.CLOUD),
    (windows_error(225), isolate.SECURED), (windows_error(1450, errno.EIO), isolate.FAILED),
    (PermissionError(errno.EACCES, "denied"), isolate.SECURED), (OSError(errno.EBUSY, "busy"), isolate.BUSY),
    (FileNotFoundError(errno.ENOENT, "gone"), isolate.FAILED), (OSError(errno.EIO, "I/O error"), isolate.FAILED)])
def test_an_error_of_opening_is_told_by_its_kind(exc, kind):
    assert isolate.kind_of(isolate.os_reason(exc)) == kind


def test_access_denied_is_tried_again_but_a_protected_file_is_not():
    assert not isolate.sticky(isolate.DENIED) and not isolate.sticky(isolate.LOCKED_BY_OTHER)
    assert isolate.sticky(extract.ENCRYPTED) and isolate.sticky(isolate.HUNG_OPEN.format(seconds=1))


def test_cloud_placeholders_are_known_by_their_attributes_only_on_windows():
    class Info:
        def __init__(self, attributes):
            self.st_file_attributes = attributes

    for attributes, online in [(0x00400000, True), (0x00040000, True), (0x00001000, True), (0x20, False)]:
        assert isolate.online_only("x", lambda _, a=attributes: Info(a), windows=True) is online
    assert isolate.online_only("x", lambda _: Info(0x00400000), windows=False) is False

    def failing(_):
        raise OSError("no")
    assert isolate.online_only("x", failing, windows=True) is False


@pytest.mark.parametrize("name,data,expected", [
    ("empty.xlsx", b"", isolate.EMPTY),
    ("cut.docx", b"PK\x03\x04" + NOISE[:200], isolate.DAMAGED_ZIP),
    ("wrapped.docx", zipped({"payload.bin": NOISE}), isolate.NO_PARTS),
    ("protected.docx", ENCRYPTED_OOXML, extract.ENCRYPTED),
    ("protected.xlsx", OLE + bytes(600) + "\x06DataSpaces".encode("utf-16-le"), extract.ENCRYPTED),
    ("drm.pdf", DRM_PDF, "암호화/보안 문서: PDF 보안 프로그램(DRM)으로 잠김 · 처리기 FOPN_foweb"),
    ("drm2.pdf", DRM_PDF_REF, "암호화/보안 문서: PDF 보안 프로그램(DRM)으로 잠김 · 처리기 MarkAnyDRM"),
    ("password.pdf", PASSWORD_PDF, None),  # an empty password may open it: the parser decides
    ("good.docx", docx("hi"), None)])
def test_headers_are_judged_before_parsing(tmp_path, name, data, expected):
    (tmp_path / name).write_bytes(data)
    assert isolate.check(tmp_path / name, Path(name).suffix, digest=True).reason == expected


def test_an_unknown_header_is_a_drm_wrapper_and_is_shown(tmp_path):
    (tmp_path / "a.hwp").write_bytes(b"<## DRM FILE ##>" + NOISE)
    reason = isolate.check(tmp_path / "a.hwp", ".hwp", digest=False).reason
    assert reason.startswith(extract.ENCRYPTED) and "<## DRM FILE ##>" in reason


def test_the_digest_is_that_of_the_whole_file(tmp_path):
    import hashlib

    data = docx("x" * 300_000)
    (tmp_path / "a.docx").write_bytes(data)
    assert isolate.check(tmp_path / "a.docx", ".docx", digest=True).sha == hashlib.sha256(data).hexdigest()


def test_parse_time_grows_with_size_but_has_a_ceiling():
    assert isolate.parse_timeout(0) == isolate.PARSE_BASE
    assert isolate.parse_timeout(50_000_000) > isolate.PARSE_BASE
    assert isolate.parse_timeout(10**12) == isolate.PARSE_MAX
    assert isolate.parse_timeout(0, base=5) == 5


# --- the worker: parsers that hang, crash or raise ----------------------------------------------

def hang(path, tmp):
    time.sleep(3600)


def crash(path, tmp):
    os._exit(3)


def fail(path, tmp):
    raise ValueError("broken table")


def fine(path, tmp):
    return Path(path).read_text(encoding="utf-8")


@pytest.fixture
def reader():
    found = isolate.Reader(stall=2.0, open_timeout=1.0)
    yield found
    found.close()


def test_a_parser_that_hangs_crashes_or_raises_costs_one_file(tmp_path, reader):
    (tmp_path / "a.txt").write_text("ok", encoding="utf-8")
    began = time.monotonic()
    with pytest.raises(extract.Unreadable, match=r"^읽는 중 응답 없음: 0\.5초"):
        reader.parse("test_isolate:hang", tmp_path / "a.txt", 0, base=0.5)
    assert time.monotonic() - began < 5
    assert reader.parse("test_isolate:fine", tmp_path / "a.txt", 0) == "ok"  # a new worker
    with pytest.raises(extract.Unreadable, match=r"^읽다가 오류: 읽는 프로그램이 비정상 종료됨 \(코드 3\)"):
        reader.parse("test_isolate:crash", tmp_path / "a.txt", 0)
    with pytest.raises(extract.Unreadable, match=r"^읽다가 오류: ValueError: broken table"):
        reader.parse("test_isolate:fail", tmp_path / "a.txt", 0)
    assert reader.parse("test_isolate:fine", tmp_path / "a.txt", 0) == "ok"
    assert reader.started == 3 and reader.isolated


@posix_only
def test_an_open_that_never_returns_is_given_up_and_the_next_file_is_read(tmp_path, reader):
    os.mkfifo(tmp_path / "blocked.docx")  # opening it for reading waits for a writer that never comes
    (tmp_path / "good.docx").write_bytes(docx("본문"))
    began = time.monotonic()
    found = reader.check(tmp_path / "blocked.docx", ".docx", True)
    assert found.reason == isolate.HUNG_OPEN.format(seconds=1.0) and time.monotonic() - began < 5
    assert reader.check(tmp_path / "good.docx", ".docx", True).reason is None
    assert reader.parse("office", tmp_path / "good.docx", 100)[0] == "본문"


def test_a_worker_that_cannot_start_leaves_the_reading_to_this_process(tmp_path, monkeypatch, capsys):
    import multiprocessing

    def broken(_):
        raise OSError("no processes here")
    monkeypatch.setattr(multiprocessing, "get_context", broken)
    (tmp_path / "good.docx").write_bytes(docx("본문"))
    found = isolate.Reader(stall=1.0)
    assert found.check(tmp_path / "good.docx", ".docx", False).reason is None
    assert found.parse("office", tmp_path / "good.docx", 100)[0] == "본문" and not found.isolated
    assert "이 프로세스에서 읽습니다" in capsys.readouterr().err


# --- a whole sync -------------------------------------------------------------------------------

def folder_project(tmp_path, files: dict) -> Project:
    data = tmp_path / "data"
    data.mkdir()
    for name, body in files.items():
        (data / name).write_bytes(body)
    project = Project(tmp_path / "p")
    project.init()
    project.save({"sources": [{"name": "s", "type": "folder", "path": str(data)}]})
    return project


def skipped(project) -> dict:
    return dict(run_query(project.warehouse, "SELECT path, reason FROM agents.skipped")["rows"])


@posix_only
def test_a_sync_full_of_protected_and_broken_documents_finishes_and_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(isolate, "OPEN_TIMEOUT", 1.0)
    for name, value in {"WATCH_EVERY": 0.05, "REPORT_EVERY": 0.1, "SLOW_NAMED": 0.2, "SLOW_LOGGED": 30}.items():
        monkeypatch.setattr(ingest, name, value)
    project = folder_project(tmp_path, {
        "good.docx": docx("환불 규정"), "note.md": b"hello\n", "protected.docx": ENCRYPTED_OOXML,
        "drm.pdf": DRM_PDF, "empty.xlsx": b"", "cut.docx": b"PK\x03\x04" + NOISE[:300],
        "garbage.pdf": b"not a pdf at all" * 10, "wrapped.hwp": b"<## DRM FILE ##>" + NOISE,
        "denied.docx": docx("x")})
    data = tmp_path / "data"
    os.mkfifo(data / "blocked.docx")
    real_walk = ingest.walk

    def walk(root, *args):  # os.walk lists a FIFO, but it is no regular file: hand it over as one
        yield from real_walk(root, *args)
        yield data / "blocked.docx", "blocked.docx", None
    monkeypatch.setattr(ingest, "walk", walk)
    if os.geteuid() == 0:
        pytest.skip("root reads a file without permissions")
    (data / "denied.docx").chmod(0)
    seen, checked = [], []
    real_check = isolate.Reader.check
    monkeypatch.setattr(isolate.Reader, "check",
                        lambda self, path, *a: checked.append(path.name) or real_check(self, path, *a))
    try:
        began = time.monotonic()
        stats = model.sync(project, progress=seen.append)
        assert time.monotonic() - began < 30
        reasons = skipped(project)
        kinds = {path: isolate.kind_of(reason) for path, reason in reasons.items()}
        assert kinds["blocked.docx"] == isolate.HUNG
        assert kinds["protected.docx"] == kinds["drm.pdf"] == kinds["wrapped.hwp"] == isolate.SECURED
        assert kinds["empty.xlsx"] == kinds["cut.docx"] == isolate.MISMATCH
        assert kinds["garbage.pdf"] == isolate.SECURED  # no PDF header at all: a wrapper as far as can be told
        assert reasons["denied.docx"] == isolate.DENIED
        assert run_query(project.warehouse, "SELECT path FROM docs.files ORDER BY 1")["rows"] == [["good.docx"], ["note.md"]]
        assert stats["files_total"] == 10 and stats["files_read"] == 2
        assert stats["unread_by_reason"] == {isolate.SECURED: 5, isolate.MISMATCH: 2, isolate.HUNG: 1}
        # While the FIFO held the open, the progress named it, from when, and what was being done.
        current = [e for e in seen if e["stage"] == "item" and e.get("path") == "blocked.docx"]
        assert current and current[-1]["step"] == "열기" and current[-1]["since"][:4].isdigit()

        # Again: the files that could not be read and did not change are not opened, and are told the same.
        checked.clear()
        began = time.monotonic()
        model.sync(project)
        assert time.monotonic() - began < 10
        assert skipped(project) == reasons
        assert not {"blocked.docx", "protected.docx", "drm.pdf", "empty.xlsx", "cut.docx", "wrapped.hwp"} & set(checked)
        assert "denied.docx" in checked  # access may be granted meanwhile: always tried

        # 다시 시도: forgotten files are opened again.
        memory = isolate.Memory(project.local / isolate.MEMORY_FILE)
        assert memory.forget(kind=isolate.HUNG) == 1
        checked.clear()
        model.sync(project)
        assert "blocked.docx" in checked and "protected.docx" not in checked
    finally:
        (data / "denied.docx").chmod(0o644)


def test_a_changed_file_is_judged_again(tmp_path):
    project = folder_project(tmp_path, {"a.docx": ENCRYPTED_OOXML})
    model.sync(project)
    assert skipped(project)["a.docx"].startswith(extract.ENCRYPTED)
    (tmp_path / "data" / "a.docx").write_bytes(docx("이제 읽힘"))
    model.sync(project)
    assert "a.docx" not in skipped(project)
    assert run_query(project.warehouse, "SELECT path FROM docs.files")["rows"] == [["a.docx"]]
    assert isolate.Memory(project.local / isolate.MEMORY_FILE).files == {}


def test_workbooks_mails_and_pdfs_are_read_in_the_worker(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.append(["id", "name"])
    book.active.append([1, "kim"])
    out = io.BytesIO()
    book.save(out)
    sys.path.insert(0, str(Path(__file__).parent))
    from test_mail import eml_file

    project = folder_project(tmp_path, {"t.xlsx": out.getvalue()})
    eml_file(tmp_path / "data" / "m.eml")
    stats = model.sync(project)
    assert stats["files_read"] == 2, skipped(project)
    tables = run_query(project.warehouse, "SELECT table_name FROM agents.tables ORDER BY 1")["rows"]
    assert any(t[0].endswith("s__t__sheet") for t in tables) and any("mails" in t[0] for t in tables)
    assert not list((tmp_path).rglob("sheet-*.ndjson"))  # the rows the worker left were taken and removed


def test_retry_through_the_server_forgets_what_was_remembered(tmp_path):
    from test_web import client, new_project, post

    with client(tmp_path / "ws") as c:
        (tmp_path / "data").mkdir()
        new_project(c, tmp_path / "data")
        project = Project(tmp_path / "ws" / "shop")
        memory = isolate.Memory(project.local / isolate.MEMORY_FILE)
        memory.remember("s", "a.docx", [1, 2, 3], extract.ENCRYPTED)
        memory.remember("s", "b.docx", [1, 2, 3], isolate.HUNG_OPEN.format(seconds=10))
        answer = post(c, "/api/projects/shop/skipped/retry", {"kind": isolate.HUNG})
        assert answer.status_code == 200 and answer.json() == {"forgotten": 1}
        assert list(isolate.Memory(project.local / isolate.MEMORY_FILE).files) == [isolate.Memory.key("s", "a.docx")]
        assert post(c, "/api/projects/shop/skipped/retry", {}).json() == {"forgotten": 1}


def test_visible_excel_sheet_reaches_wiki_with_merged_labels_after_sync_and_reuse(tmp_path):
    import openpyxl
    from askdb import wiki_build

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "결산"
    for row in [["부서", "상반기", None], [None, "1월", "2월"], ["기획", 0, 10], [None, 20, None]]:
        sheet.append(row)
    for ref in ("A1:A2", "B1:C1", "A3:A4"):
        sheet.merge_cells(ref)
    hidden = book.create_sheet("숨김")
    hidden.sheet_state = "hidden"
    hidden.append(["이름"])
    hidden.append(["숨긴 항목"])
    out = io.BytesIO()
    book.save(out)
    project = folder_project(tmp_path, {"report.xlsx": out.getvalue()})
    for _ in range(2):
        model.sync(project)
        document = wiki_build.gather(project)["documents"]["s", "report.xlsx"]
        text = "\n".join(p["text"] for p in document["parts"])
        assert "결산 · A1:C4" in text and "숨긴 항목" not in text
        assert "부서 | 상반기 / 1월 | 상반기 / 2월" in text
        assert text.count("기획 | 0 | 10") == text.count("기획 | 20 |") == 1
