"""PDF and Hancom files. Every fixture is generated here; pypdf and olefile are optional."""
import io
import json
import struct
import sys
import time
import zipfile
import zlib
from types import ModuleType

import pytest

from askdb import extract, ingest
from askdb.config import Project
from askdb.db import run_query
from askdb.model import sync


def zipped(members: dict, compression=zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return out.getvalue()


def folder_project(tmp_path, files: dict) -> Project:
    data = tmp_path / "data"
    data.mkdir()
    for name, content in files.items():
        (data / name).write_bytes(content)
    project = Project(tmp_path / "project")
    project.init()
    project.save({"sources": [{"name": "s", "type": "folder", "path": str(data)}]})
    return project


def rows(project, sql):
    return run_query(project.warehouse, sql)["rows"]


def read(tmp_path, name: str, content: bytes):
    path = tmp_path / name
    path.write_bytes(content)
    return extract.text_of(path)


def refused(tmp_path, name: str, content: bytes) -> str:
    with pytest.raises(extract.Unreadable) as caught:
        read(tmp_path, name, content)
    return str(caught.value)


# ---- HWPX (standard library only) ----

def paragraph(text: str) -> str:
    return f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>"


def table(*rows_of_cells) -> str:
    return "<hp:tbl>" + "".join(
        "<hp:tr>" + "".join(f"<hp:tc><hp:subList>{cell}</hp:subList></hp:tc>" for cell in row) + "</hp:tr>"
        for row in rows_of_cells) + "</hp:tbl>"


def section(body: str) -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?><hs:sec>{body}</hs:sec>'


def hwpx(*bodies: str, **extra) -> bytes:
    members = {f"Contents/section{n}.xml": section(body) for n, body in enumerate(bodies)}
    return zipped({**members, **extra})


def test_hwpx_text(tmp_path):
    inner = table([paragraph("원"), paragraph("달러")], [paragraph("1"), paragraph("2")])
    outer = table([paragraph("항목"), paragraph("금액") + paragraph("(원)")],
                  [paragraph("합계"), "<hp:p><hp:run>" + inner + "</hp:run></hp:p>"],
                  ["<hp:p/>", paragraph("끝")])
    first = (paragraph("지출 &amp; 정산") + "<hp:p><hp:run><hp:t>표 앞</hp:t>" + outer
             + "<hp:t>표 뒤</hp:t></hp:run></hp:p>"
             + paragraph('가<hp:tab width="4"/>나<hp:lineBreak/>다') + "<hp:p><hp:run><hp:t/></hp:run></hp:p>")
    later = {f"Contents/section{n}.xml": section(paragraph(f"구역 {n}")) for n in (10, 2, 1)}
    text, notes = read(tmp_path, "a.hwpx", hwpx(first, **later))
    assert notes == []
    assert text.split("\n") == ["지출 & 정산", "표 앞", "항목 | 금액 / (원)", "합계 | 원 | 달러 ; 1 | 2",
                                " | 끝", "표 뒤", "가\t나 다", "구역 1", "구역 2", "구역 10"]


def test_hwpx_cut_inside_a_table_keeps_what_was_read():
    xml = "<hs:sec><hp:tbl><hp:tr><hp:tc><hp:p><hp:t>반쯤"
    assert extract.hwpx_lines(xml, extract.deadline()) == ["반쯤"]


def flag_encrypted(archive: bytes) -> bytes:
    data = bytearray(archive)
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = data.find(signature)
        while at >= 0:
            data[at + offset] |= 1
            at = data.find(signature, at + 4)
    return bytes(data)


def test_hwpx_refusals(tmp_path):
    assert refused(tmp_path, "a.hwpx", zipped({"Contents/section1.xml": section("")})) == "HWPX 형식이 아닙니다"
    manifest = {"META-INF/manifest.xml": "<m><odf:encryption-data/></m>"}
    assert refused(tmp_path, "b.hwpx", hwpx(paragraph("x"), **manifest)) == extract.LOCKED
    assert refused(tmp_path, "c.hwpx", flag_encrypted(hwpx(paragraph("x")))) == extract.LOCKED
    assert refused(tmp_path, "d.hwpx", zipped({"Contents/section0.xml": b"\x8f\x01garbage"})) == extract.LOCKED
    bzip2 = zipped({"Contents/section0.xml": section(paragraph("x"))}, zipfile.ZIP_BZIP2)
    assert refused(tmp_path, "e.hwpx", bzip2) == "지원하지 않는 압축 방식입니다"


def test_zip_limits(tmp_path, monkeypatch):
    many = hwpx(paragraph("x"), **{f"BinData/{n}": b"" for n in range(extract.MAX_ENTRIES)})
    assert refused(tmp_path, "many.hwpx", many) == "압축 파일 안의 항목이 너무 많습니다"
    big = zipped({"x": b"\0" * 100_000_000})
    with zipfile.ZipFile(io.BytesIO(big)) as archive:
        assert len(extract.zip_member(archive, archive.getinfo("x"), 1000)) == 1001
    monkeypatch.setattr(extract, "MAX_BYTES", 400)
    long = hwpx(paragraph("앞") + paragraph("x" * 1000), paragraph("둘째 구역"))
    text, notes = read(tmp_path, "long.hwpx", long)
    assert text.startswith("앞") and "둘째" not in text and notes == [extract.CUT]
    monkeypatch.setattr(extract, "MAX_CHARS", 3)
    assert read(tmp_path, "chars.hwpx", hwpx(paragraph("123456"))) == ("123", [extract.CUT])


@pytest.mark.parametrize("xml", [
    "<" * 2_000_000, "<a:t " * 400_000, "<hp:tbl>" * 300_000, "<hp:t>" + "&" * 1_000_000,
    "<hp:tbl><hp:tr>" + "<hp:tc></hp:tc>" * 200_000, "<" + "a" * 2_000_000,
    "<hp:tbl><hp:tr><hp:tc>" * 20 + "<hp:p><hp:t>x</hp:t></hp:p>" * 100_000,
])
def test_hostile_hwpx_is_linear(xml):
    started = time.perf_counter()
    extract.hwpx_lines(xml, extract.deadline())
    assert time.perf_counter() - started < 2


# ---- HWP 5 ----

def record(tag: int, payload: bytes) -> bytes:
    size = len(payload)
    if size < 0xFFF:
        return struct.pack("<I", tag | size << 20) + payload
    return struct.pack("<II", tag | 0xFFF << 20, size) + payload


def text_record(*parts) -> bytes:
    """Strings become UTF-16LE; integers are single code units."""
    return record(67, b"".join(struct.pack("<H", p) if isinstance(p, int) else p.encode("utf-16-le")
                               for p in parts))


def deflated(data: bytes) -> bytes:
    deflater = zlib.compressobj(wbits=-15)
    return deflater.compress(data) + deflater.flush()


def file_header(flags: int = 1, major: int = 5) -> bytes:
    return (b"HWP Document File".ljust(32, b"\0") + bytes([0, 0, 0, major])
            + struct.pack("<I", flags)).ljust(256, b"\0")


def test_hwp_records():
    controls = ("표", 11, 0x6C74, 0x6274, 0xD800, 0, 0, 0, 11, "안", 9, 0, 0, 0, 0, 0, 0, 9,
                24, "끝", 30, "!", 10, "둘째 줄", 13)
    data = (record(66, b"\x01" * 22) + text_record(*controls) + text_record("가" * 3000)
            + text_record("\U0001F600") + record(67, b"x" * 100)[:20])
    assert list(extract.hwp_paragraphs(data, extract.deadline())) == [
        "표안\t끝 !\n둘째 줄", "가" * 3000, "\U0001F600"]
    started = time.perf_counter()
    assert list(extract.hwp_paragraphs(b"\xff" * 5_000_000, extract.deadline())) == []
    assert list(extract.hwp_paragraphs(record(0, b"") * 500_000, extract.deadline())) == []
    assert time.perf_counter() - started < 5


def ole_bytes(streams: dict) -> bytes:
    """A minimal OLE2 file: one FAT sector, no mini stream (every stream is padded to 4096)."""
    end, free, fat_mark = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
    entries = [{"name": "Root Entry", "type": 5, "data": b""}]
    folders = {"": 0}
    for path, data in streams.items():
        folder, _, name = path.rpartition("/")
        if folder and folder not in folders:
            folders[folder] = len(entries)
            entries.append({"name": folder, "type": 1, "data": b"", "parent": 0})
        entries.append({"name": name, "type": 2, "data": data.ljust(4096, b"\0"),
                        "parent": folders[folder]})
    for number, entry in enumerate(entries):  # siblings as a right-leaning chain
        children = [n for n, e in enumerate(entries) if e.get("parent") == number]
        entry["child"] = children[0] if children else free
        for left, right in zip(children, children[1:]):
            entries[left]["right"] = right
    directory_sectors = (len(entries) + 3) // 4
    fat = [fat_mark] + [n + 1 for n in range(1, directory_sectors)] + [end]
    body = b""
    for entry in entries:
        size = len(entry["data"])
        sectors = (size + 511) // 512
        entry["start"] = len(fat) if sectors else end
        fat += [len(fat) + n + 1 for n in range(sectors - 1)] + ([end] if sectors else [])
        body += entry["data"].ljust(sectors * 512, b"\0")
    assert len(fat) <= 128
    directory = b""
    for entry in entries:
        name = (entry["name"] + "\0").encode("utf-16-le")
        directory += (name.ljust(64, b"\0")
                      + struct.pack("<HBBIII", len(name), entry["type"], 1, free,
                                    entry.get("right", free), entry["child"])
                      + b"\0" * 36 + struct.pack("<IQ", entry["start"], len(entry["data"])))
    header = (bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 16
              + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6
              + struct.pack("<IIIIIIIII", 0, 1, 1, 0, 4096, end, 0, end, 0)
              + struct.pack("<109I", 0, *[free] * 108))
    return (header + struct.pack("<128I", *fat, *[free] * (128 - len(fat)))
            + directory.ljust(directory_sectors * 512, b"\0") + body)


def fake_olefile() -> ModuleType:
    """Reads a JSON "container": {stream name: hex}."""
    module = ModuleType("olefile")

    class OleFileIO:
        def __init__(self, path):
            with open(path, "rb") as handle:
                self.streams = {k: bytes.fromhex(v) for k, v in json.load(handle).items()}

        def exists(self, name):
            return name in self.streams

        def openstream(self, name):
            return io.BytesIO(self.streams[name])

        def close(self):
            pass

    def is_ole(path):
        with open(path, "rb") as handle:
            return handle.read(1) == b"{"

    module.OleFileIO, module.isOleFile = OleFileIO, is_ole
    return module


@pytest.fixture(params=["fake", "olefile"])
def container(request, monkeypatch):
    """Build an .hwp from its streams, for the fake module and for the real one."""
    if request.param == "fake":
        monkeypatch.setitem(sys.modules, "olefile", fake_olefile())
        return lambda streams: json.dumps({k: v.hex() for k, v in streams.items()}).encode()
    pytest.importorskip("olefile")
    return ole_bytes


def test_hwp_compressed_and_plain_sections(tmp_path, container):
    sections = [text_record("첫 구역 휴가 규정", 13) + text_record(13), text_record("둘째 구역", 13)]
    for flags, pack in ((1, deflated), (0, bytes)):
        streams = {"FileHeader": file_header(flags)}
        streams |= {f"BodyText/Section{n}": pack(data) for n, data in enumerate(sections)}
        assert read(tmp_path, "a.hwp", container(streams)) == ("첫 구역 휴가 규정\n둘째 구역", [])


def test_hwp_refusals_and_preview(tmp_path, container):
    body = {"BodyText/Section0": deflated(text_record("본문", 13))}
    for flags in (1 << 1, 1 << 4, 1 << 8, 1 << 10):
        protected = container({"FileHeader": file_header(flags), **body})
        assert refused(tmp_path, "a.hwp", protected) == extract.LOCKED_HWP
    preview = {"FileHeader": file_header(1 << 2), "PrvText": "미리보기\r\n둘".encode("utf-16-le")}
    text, notes = read(tmp_path, "b.hwp", container(preview))
    assert text == "미리보기\n둘" and notes[0].startswith("배포용 문서")
    assert refused(tmp_path, "c.hwp", container({"FileHeader": file_header(1 << 2)})) == extract.LOCKED_HWP
    old = container({"FileHeader": file_header(major=3), **body})
    assert refused(tmp_path, "d.hwp", old) == extract.NOT_HWP
    assert refused(tmp_path, "e.hwp", container({"FileHeader": file_header()})) == extract.NOT_HWP
    assert refused(tmp_path, "f.hwp", b"HWP Document File V3.00") == extract.NOT_HWP


def test_hwp_deflate_bomb_stops_at_the_budget(tmp_path, container, monkeypatch):
    monkeypatch.setattr(extract, "MAX_BYTES", 100_000)
    bomb = deflated(text_record("앞", 13) + b"\0" * 20_000_000)
    streams = {"FileHeader": file_header(), "BodyText/Section0": bomb,
               "BodyText/Section1": deflated(text_record("뒤", 13))}
    assert read(tmp_path, "bomb.hwp", container(streams)) == ("앞", [extract.CUT])


# ---- PDF through a fake pypdf ----

def fake_pypdf(pages, encrypted=False, decrypts=1) -> ModuleType:
    """`pages` holds strings, exceptions to raise, or callables taking the visitor."""
    module = ModuleType("pypdf")

    class Page:
        def __init__(self, content):
            self.content = content

        def extract_text(self, visitor_operand_before=None):
            if isinstance(self.content, Exception):
                raise self.content
            return self.content(visitor_operand_before) if callable(self.content) else self.content

    class PdfReader:
        is_encrypted = encrypted

        def __init__(self, path, strict=False):
            self.pages = [Page(content) for content in pages]

        def decrypt(self, password):
            if isinstance(decrypts, Exception):
                raise decrypts
            return decrypts

    module.PdfReader = PdfReader
    return module


def test_pdf_pages_and_notes(tmp_path, monkeypatch):
    def use(*args, **kwargs):
        monkeypatch.setitem(sys.modules, "pypdf", fake_pypdf(*args, **kwargs))

    words = "분기 매출 보고서 첫 장입니다"
    use([words, "", words, "- 4 -", RuntimeError("broken page")])
    text, notes = read(tmp_path, "a.pdf", b"%PDF")
    assert text == f"## 1쪽\n{words}\n## 3쪽\n{words}\n## 4쪽\n- 4 -"
    assert notes == ["5쪽 중 2쪽은 글자가 없습니다(이미지)", "5쪽 중 1쪽은 읽지 못했습니다"]
    use([])
    assert refused(tmp_path, "a.pdf", b"%PDF") == "페이지가 없는 PDF입니다"
    use(["", "  1  "])
    assert refused(tmp_path, "a.pdf", b"%PDF").startswith("스캔한(이미지) PDF")
    use([ValueError("x")])
    assert refused(tmp_path, "a.pdf", b"%PDF") == "PDF의 글자를 읽지 못했습니다"
    use(["�" * 70 + "가" * 30])
    assert refused(tmp_path, "a.pdf", b"%PDF") == "글자 정보가 없는 글꼴이라 읽을 수 없습니다"
    use([words + "\ud800\0"])  # a lone surrogate must not reach the database
    assert read(tmp_path, "a.pdf", b"%PDF")[0].endswith(words + "�")
    use([words] * (extract.MAX_PAGES + 1))
    assert read(tmp_path, "a.pdf", b"%PDF")[1] == [f"{extract.MAX_PAGES}쪽까지만 읽었습니다"]


def test_pdf_passwords(tmp_path, monkeypatch):
    class DependencyError(Exception):
        pass

    for decrypts in (0, DependencyError("cryptography is required")):
        monkeypatch.setitem(sys.modules, "pypdf", fake_pypdf(["x" * 20], True, decrypts))
        assert refused(tmp_path, "a.pdf", b"%PDF") == extract.LOCKED_PDF
    monkeypatch.setitem(sys.modules, "pypdf", fake_pypdf(["x" * 20], True, 1))
    assert read(tmp_path, "a.pdf", b"%PDF")[0] == "## 1쪽\n" + "x" * 20


# ---- in a sync ----

def test_sync_indexes_hwpx_like_any_document(tmp_path, monkeypatch):
    body = paragraph("환불 규정 안내") + paragraph("password: hunter2hunter")
    project = folder_project(tmp_path, {"규정.hwpx": hwpx(body), "bad.hwpx": b"not a zip"})
    sync(project)
    assert rows(project, "SELECT path, ext, lines FROM docs.files") == [["규정.hwpx", ".hwpx", 2]]
    assert rows(project, "SELECT content FROM docs.chunks") == [["환불 규정 안내\npassword: [REDACTED]"]]
    assert rows(project, "SELECT path FROM docs.search('환불 규정') LIMIT 1") == [["규정.hwpx"]]
    skipped = dict(rows(project, "SELECT path, reason FROM agents.skipped"))
    assert skipped["규정.hwpx:2"] == "비밀값 가림 1줄" and skipped["bad.hwpx"].startswith("읽기 실패")
    monkeypatch.setattr(ingest, "MAX_OFFICE", 10)
    sync(project)
    assert dict(rows(project, "SELECT path, reason FROM agents.skipped"))["규정.hwpx"] == "크기 초과"


def test_missing_packages_never_fail_a_sync(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdf", None)  # makes `import pypdf` raise ImportError
    monkeypatch.setitem(sys.modules, "olefile", None)
    assert extract.available() == {"pdf": False, "hwp": False}
    project = folder_project(tmp_path, {"a.pdf": b"%PDF-1.7", "b.hwp": b"x", "c.hwpx": hwpx(paragraph("읽힘"))})
    sync(project)
    assert rows(project, "SELECT path FROM docs.files") == [["c.hwpx"]]
    skipped = dict(rows(project, "SELECT path, reason FROM agents.skipped"))
    assert skipped == {path: extract.PACKAGES[path[1:]][1] for path in ("a.pdf", "b.hwp")}


def test_a_slow_file_times_out_and_the_next_one_loads(tmp_path, monkeypatch):
    def forever(visitor):
        while True:
            visitor(None, None, None, None)

    monkeypatch.setitem(sys.modules, "pypdf", fake_pypdf([forever]))
    monkeypatch.setattr(extract, "TIMEOUT", 0.3)
    project = folder_project(tmp_path, {"a.pdf": b"%PDF", "b.hwpx": hwpx(paragraph("다음 파일"))})
    sync(project)
    assert rows(project, "SELECT path FROM docs.files") == [["b.hwpx"]]
    assert dict(rows(project, "SELECT path, reason FROM agents.skipped")) == {"a.pdf": "시간 초과(0.3초)"}


def test_deadline_is_checked_between_sections(tmp_path, monkeypatch):
    monkeypatch.setattr(extract, "TIMEOUT", -1)
    assert refused(tmp_path, "a.hwpx", hwpx(paragraph("x"))).startswith("시간 초과")


# ---- the real packages ----

def pdf_bytes(content: bytes, font: str, *extra: bytes) -> bytes:
    """A one-page PDF; objects 5 and up are `extra`."""
    def stream(data: bytes) -> bytes:
        packed = zlib.compress(data)
        return b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream" % (len(packed), packed)

    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Contents 4 0 R "
               b"/Resources << /Font << /F1 %s >> >> >>" % font.encode(), stream(content),
               *(stream(e) if e.startswith(b"/CIDInit") else e for e in extra)]
    out, offsets = bytearray(b"%PDF-1.7\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


HELVETICA = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"


def english_pdf(text: str = "Hello 123 from a real PDF") -> bytes:
    return pdf_bytes(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode(), HELVETICA)


def korean_pdf(text: str) -> bytes:
    codes = "".join(f"{n:04X}" for n in range(1, len(text) + 1))
    pairs = "\n".join(f"<{n:04X}> <{ord(c):04X}>" for n, c in enumerate(text, 1))
    cmap = (f"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            f"1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
            f"{len(text)} beginbfchar\n{pairs}\nendbfchar\nendcmap\nend\nend").encode()
    font = "<< /Type /Font /Subtype /Type0 /BaseFont /K /Encoding /Identity-H " \
           "/DescendantFonts [5 0 R] /ToUnicode 6 0 R >>"
    descendant = (b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /K /DW 1000 "
                  b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>")
    return pdf_bytes(f"BT /F1 12 Tf 20 200 Td <{codes}> Tj ET".encode(), font, descendant, cmap)


def test_real_pypdf_reads_english_and_korean(tmp_path):
    pytest.importorskip("pypdf")
    assert read(tmp_path, "en.pdf", english_pdf()) == ("## 1쪽\nHello 123 from a real PDF", [])
    korean = "분기매출보고서환불규정안내문"
    assert read(tmp_path, "ko.pdf", korean_pdf(korean)) == (f"## 1쪽\n{korean}", [])


def test_real_pypdf_passwords(tmp_path):
    pypdf = pytest.importorskip("pypdf")
    for user, readable in (("secret", False), ("", True)):
        writer = pypdf.PdfWriter(clone_from=io.BytesIO(english_pdf()))
        writer.encrypt(user_password=user, owner_password="owner", algorithm="RC4-128")
        out = io.BytesIO()
        writer.write(out)
        if readable:  # only printing is restricted
            assert "Hello 123" in read(tmp_path, "a.pdf", out.getvalue())[0]
        else:
            assert refused(tmp_path, "a.pdf", out.getvalue()) == extract.LOCKED_PDF


def test_real_pypdf_limits(tmp_path, monkeypatch):
    pypdf = pytest.importorskip("pypdf")
    bomb = pdf_bytes(b" " * 5_000_000 + b"BT /F1 12 Tf (hidden words here) Tj ET", HELVETICA)
    assert "hidden words" in read(tmp_path, "ok.pdf", bomb)[0]
    monkeypatch.setattr(extract, "MAX_BYTES", 1_000_000)
    assert refused(tmp_path, "bomb.pdf", bomb) == "PDF의 글자를 읽지 못했습니다"
    assert pypdf.get_configuration().zlib_maximum_output_length == 75_000_000  # restored


def test_real_pypdf_calls_the_deadline_inside_a_page(tmp_path, monkeypatch):
    pytest.importorskip("pypdf")
    calls = []

    def deadline():
        def check(*operator):
            calls.append(operator)
            if operator:
                raise extract.Unreadable("시간 초과")

        return check

    monkeypatch.setattr(extract, "deadline", deadline)
    assert refused(tmp_path, "a.pdf", english_pdf()) == "시간 초과"
    assert calls[-1]


def test_real_packages_through_a_sync(tmp_path):
    pytest.importorskip("pypdf")
    pytest.importorskip("olefile")
    hwp = ole_bytes({"FileHeader": file_header(),
                     "BodyText/Section0": deflated(text_record("출장비 정산 기준", 13))})
    broken = bytes.fromhex("D0CF11E0A1B11AE1") + b"\xff" * 1000
    project = folder_project(tmp_path, {"a.pdf": english_pdf(), "b.hwp": hwp,
                                        "c.pdf": b"%PDF-1.7 nothing", "d.hwp": broken})
    sync(project)
    assert rows(project, "SELECT path FROM docs.files ORDER BY path") == [["a.pdf"], ["b.hwp"]]
    assert rows(project, "SELECT path FROM docs.search('출장비 정산') LIMIT 1") == [["b.hwp"]]
    skipped = dict(rows(project, "SELECT path, reason FROM agents.skipped"))
    assert set(skipped) == {"c.pdf", "d.hwp"}
    assert all(reason.startswith("읽기 실패") for reason in skipped.values()), skipped


def test_source_and_config_files_are_read(tmp_path):
    names = ["a.vue", "b.svelte", "c.scala", "d.gradle", "e.xml", "f.properties", "g.ps1", "h.tf", "i.R",
             "j.mjs", "k.json5", "l.cshtml"]
    p = folder_project(tmp_path, {name: b"hello\n" for name in names})
    sync(p)
    assert [path for path, in rows(p, "SELECT path FROM docs.files ORDER BY path")] == names


def test_files_without_an_extension_are_read_only_when_they_are_plain_text(tmp_path):
    read_ = {"README": "설명\n".encode(), "bin/run": b"#!/bin/sh\necho hi\n", "Jenkinsfile": b"pipeline {}\n"}
    binary = {"program": b"\x7fELF\0\0", "latin": b"caf\xe9\n", "late_nul": b"a" * 5000 + b"\0"}
    hidden = {name: b"export TOKEN=abc\n" for name in (".envrc", ".htpasswd", ".kube/config", "id_ecdsa",
                                                      "passwords", "db_password", "api_token")}
    refused_ = {name: b"x\n" for name in ("credentials", "id_rsa", "secrets")}
    p = folder_project(tmp_path, {})
    for name, content in {**read_, **binary, **hidden, **refused_}.items():
        (tmp_path / "data" / name).parent.mkdir(exist_ok=True)
        (tmp_path / "data" / name).write_bytes(content)
    sync(p)
    assert sorted(path for path, in rows(p, "SELECT path FROM docs.files")) == sorted(read_)
    reasons = dict(rows(p, "SELECT path, reason FROM agents.skipped"))
    assert reasons == {**{name: "지원하지 않는 형식 또는 크기" for name in {**binary, **hidden}},
                       **{name: "secret" for name in refused_}}
