"""Mail read through a running Outlook (outlook_live.py), on macOS: the script is checked as text, the
runner with real Python child processes, and everything after the script against `Outlook`, a fake
that reads the values written into each script and answers the way the script is meant to (the
batch loop of `items` is re-done here in Python). Nothing here has talked to a real Outlook."""
import base64
import datetime as dt
import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest

from askdb import mailbox, outlook_live as OL, shellfind, sources
from askdb.config import Project
from askdb.db import run_query
from askdb.model import build_warehouse

M = mailbox
STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
UID = bytes(range(16))
NOW = dt.datetime(2026, 12, 16, 3, 0, tzinfo=dt.timezone.utc)


def pst_entry(nid: int) -> str:
    """A PST EntryID: 4 zero flag bytes, a 16-byte provider UID, the node id (little endian)."""
    return (b"\0\0\0\0" + UID + nid.to_bytes(4, "little")).hex().upper()


EXCHANGE = "00000000" + "AB" * 66  # a 70-byte long-term id of an Exchange/OST store
STORE = "AA" * 20
ROOT, INBOX, SENT, DELETED, JUNK = (pst_entry(n) for n in (0x8022, 0x8062, 0x8082, 0x80A2, 0x80C2))
PROJECT_SUB, OLD_TRASH, CALENDAR, NAMED_TRASH = (pst_entry(n) for n in (0x80E2, 0x8102, 0x8122, 0x8142))


def ticks(when: dt.datetime) -> int:
    return OL.net_ticks(when)


def iso(t: int) -> str:
    when = OL.NET_EPOCH + dt.timedelta(microseconds=t // 10)
    return when.isoformat().replace("+00:00", "Z")


class Outlook:
    """Stands in for run_process: one store, folders with roles, items with change times."""

    def __init__(self):
        self.folders = [
            {"id": ROOT, "parent": "", "name": "개인 폴더", "type": 0, "role": ""},
            {"id": INBOX, "parent": ROOT, "name": "받은 편지함", "type": 0, "role": "inbox"},
            {"id": PROJECT_SUB, "parent": INBOX, "name": "프로젝트", "type": 0, "role": ""},
            {"id": SENT, "parent": ROOT, "name": "보낸 편지함", "type": 0, "role": "sent"},
            {"id": DELETED, "parent": ROOT, "name": "지운 편지함", "type": 0, "role": "deleted"},
            {"id": OLD_TRASH, "parent": DELETED, "name": "예전 것", "type": 0, "role": ""},
            {"id": JUNK, "parent": ROOT, "name": "정크 메일", "type": 0, "role": "junk"},
            {"id": CALENDAR, "parent": ROOT, "name": "일정", "type": 1, "role": ""},
            {"id": NAMED_TRASH, "parent": ROOT, "name": "Deleted Items", "type": 0, "role": ""}]
        self.items: dict[str, list[dict]] = {f["id"]: [] for f in self.folders}
        self.calls: list[dict] = []
        self.down = False
        self.fail_at: int | None = None  # the n-th items call (1-based) fails
        self.counts: dict[str, int] = {}

    def add(self, folder, nid, subject, minute, body="본문입니다", received=None, att=None):
        t = ticks(NOW - dt.timedelta(days=30) + dt.timedelta(minutes=minute))
        rt = ticks(received) if received else t
        self.items[folder] = [r for r in self.items[folder] if r["id"] != pst_entry(nid)]
        self.items[folder].append({
            "t": "i", "f": folder, "id": pst_entry(nid), "cls": "IPM.Note", "mt": t, "rt": rt,
            "subject": subject, "sender": "김철수", "email": "/O=EXCHANGELABS/OU=EXCHANGE/CN=KIM",
            "smtp": "kim@example.com", "to": "이영희; 박민수", "cc": "", "sent": iso(rt), "received": iso(rt),
            "created": iso(rt), "modified": iso(t), "size": 4096, "mid": f"<{nid}@example.com>", "body": body,
            "cut": False, "natt": len(att or []), "att": att or []})

    def remove(self, folder, nid):
        self.items[folder] = [r for r in self.items[folder] if r["id"] != pst_entry(nid)]

    @staticmethod
    def values(argv) -> dict:
        text = base64.b64decode(argv[7]).decode("utf-16-le")
        grab = lambda pattern: re.search(pattern, text).group(1)  # noqa: E731
        return {"mode": grab(r"\$mode = '(\w+)'"), "folder": grab(r"\$folderId = '(\w*)'"),
                "store": grab(r"\$storeId = '(\w*)'"), "mark": int(grab(r"\$markTicks = \[long\](\d+)")),
                "at": int(grab(r"\$markAt = \[long\](\d+)")), "since": int(grab(r"\$sinceTicks = \[long\](\d+)")),
                "batch": int(grab(r"\$batch = (\d+)")), "scan": int(grab(r"\$scanMost = (\d+)")),
                "hard": int(grab(r"\$hard = (\d+)")), "data": int(grab(r"\$dataCount = (\d+)"))}

    def __call__(self, argv, timeout, limit):
        p = self.values(argv)
        self.calls.append(p)
        if self.down:
            return b'{"t":"e","code":"not_running"}\n'
        lines = ["PowerShell 경고 한 줄"]
        if p["mode"] == "folders":
            lines.append({"t": "s", "id": STORE, "name": "개인 폴더", "root": ROOT})
            for f in self.folders:
                lines.append({"t": "f", **f, "store": STORE, "cls": "", "unread": 0,
                              "count": self.counts.get(f["id"], len(self.items[f["id"]]))})
            lines.append({"t": "end", "folders": len(self.folders), "deep": 0})
        elif p["mode"] == "ids":
            lines += [{"t": "d", "id": r["id"]} for r in self.items[p["folder"]]]
            lines.append({"t": "end", "count": len(self.items[p["folder"]]), "broken": 0})
        else:
            if self.fail_at and sum(c["mode"] == "items" for c in self.calls) == self.fail_at:
                raise OL.Unavailable(OL.TIMEOUT.format(300))
            lines += self.batch(p)
        return "\r\n".join(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False) for x in lines).encode()

    def batch(self, p):
        """The loop of the script's `items` mode."""
        mark, at, since = p["mark"], p["at"], p["since"]
        last_t, last_n, at_mark, emitted, scanned, more, out = mark, at, 0, 0, 0, False, []
        for record in sorted(self.items[p["folder"]], key=lambda r: r["mt"]):
            t = record["mt"]
            if t < mark:
                continue
            if t == mark:
                at_mark += 1
                if at_mark <= at:
                    continue
            if t > last_t:
                if emitted >= p["batch"] or scanned >= p["scan"]:
                    more = True
                    break
                last_t, last_n = t, 0
            elif emitted >= p["hard"]:
                more = True
                break
            last_n += 1
            scanned += 1
            if since and record["rt"] < since:
                continue
            data = p["data"]
            att = [[a[0], a[1], (a[2] if data and len(a) > 2 else None)] for a in record["att"]]
            out.append({**record, "att": att})
            emitted += 1
        return [*out, {"t": "end", "mark": last_t, "at": last_n, "more": more, "emitted": emitted,
                       "scanned": scanned, "how": "restrict", "long": 0, "broken": 0}]

    def items_calls(self):
        return [c for c in self.calls if c["mode"] == "items"]


ENTRY = {"name": "outlook", "type": "outlook-live", "consent": True, "consent_at": "2026-12-16T09:00:00"}
SMALL = OL.Limits(batch=2, pause=0)


def sync(store, outlook, entry=None, limits=SMALL, clock=NOW, **extra):
    return OL.sync(store, "outlook", entry or ENTRY, run=outlook, windows=True, limits=limits,
                   now=lambda: clock.timestamp(), sleep=lambda s: None, **extra)


def loaded(store, rel="Outlook/전체"):
    import duckdb

    from askdb import ingest

    con = duckdb.connect()
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA docs")
    con.execute("CREATE TABLE docs.files (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT, "
                "lines BIGINT, sha256 VARCHAR, has_private_key BOOLEAN)")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source VARCHAR, path VARCHAR, "
                "start_line BIGINT, end_line BIGINT, content VARCHAR)")
    loader = ingest.Loader(con, store)
    loader.options["outlook"] = {"name": "outlook", "type": "outlook-live"}
    M.load(con, loader, "outlook", rel, M.store_paths(store, "outlook", rel)[0])
    return con, loader


def subjects(store):
    con, _ = loaded(store)
    return sorted(s for s, in con.execute("SELECT path FROM docs.files").fetchall())


# --- the script -----------------------------------------------------------------------------------

FORBIDDEN = ["Send", "Delete", "Move", "Save", "SaveAs", "SaveAsFile", "Display", "Reply", "ReplyAll", "Forward",
             "CreateItem", "Add(", "Copy", "Close(", "PrintOut", "MarkAsTask", "Set-", "Remove-", "Out-File",
             "Invoke-Expression", "iex", "Start-Process", "Quit", "Logon", "Execute", "Restore", "Clear-", "New-Item",
             "Stop-Process", "Invoke-", "SetProperty", "DeleteProperty", "Recipients.Add", "Mark-"]


def forbidden_in(text: str) -> list[str]:
    found = []
    for word in FORBIDDEN:
        tail = "" if word.endswith(("(", "-")) else r"(?![\w])"
        if re.search(r"(?<![\w-])" + re.escape(word) + tail, text, re.IGNORECASE):
            found.append(word)
    return found


@pytest.mark.parametrize("mode", ["folders", "items", "ids"])
def test_the_script_names_no_writing_sending_or_running_api(mode):
    text = OL.script(mode, store_name="개인 폴더 ' \u2019; Remove-Item C:\\", folder=INBOX, store_id=STORE,
                     mark=5, at=1, since=3, data=True)
    assert forbidden_in(text) == []
    assert "SaveAsFile" not in text and "0x37010102" in text  # attachment bytes only through GetProperty
    assert "GetNamespace('MAPI')" in text and "Get-Process -Name OUTLOOK" in text


def test_the_check_itself_catches_the_words():
    assert forbidden_in("$item.Send()") == ["Send"] and forbidden_in("$x.Add($y)") == ["Add("]
    assert forbidden_in("Set-Content a") == ["Set-"] and forbidden_in("$m.SenderName $f.DisplayName $i.SetColumns") == []


def test_the_script_takes_its_values():
    text = OL.script("items", folder=INBOX, store_id=STORE, mark=123, at=4, since=99, data=True,
                     limits=OL.Limits(batch=7, scan=70, hard=30, body=99))
    values = Outlook.values(OL.command(text))
    assert values == {"mode": "items", "folder": INBOX, "store": STORE, "mark": 123, "at": 4, "since": 99,
                      "batch": 7, "scan": 70, "hard": 30, "data": 5}
    assert "$maxBody = 99" in text and "'.pdf', '.hwp'" in text and "@(6, 'inbox')" in text and "@(23, 'junk')" in text
    assert "$dataCount = 0" in OL.script("items", folder=INBOX, store_id=STORE)  # attachments: names only
    assert not re.search(r"__[A-Z]+__", text)  # every placeholder filled
    encoded = base64.b64encode("보관 '; exit".encode()).decode()
    assert f"FromBase64String('{encoded}')" in OL.script("folders", store_name="보관 '; exit")
    for bad in ("AB'; exit", "12 34", "ZZ"):
        with pytest.raises(ValueError):
            OL.script("items", folder=bad, store_id=STORE)


def test_command_is_an_argument_list_with_an_encoded_script():
    text = OL.script("items", folder=EXCHANGE, store_id="AB" * 300)
    argv = OL.command(text, {"SystemRoot": r"D:\Win"})
    assert argv[0] == r"D:\Win\System32\WindowsPowerShell\v1.0\powershell.exe"
    assert argv[1:7] == ["-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass", "-EncodedCommand"]
    assert base64.b64decode(argv[7]).decode("utf-16-le") == text
    assert len(" ".join(argv)) < 32_000  # the Windows command line limit, with a long Exchange store id


# --- running it -----------------------------------------------------------------------------------

def test_run_process_returns_stdout():
    out = OL.run_process([sys.executable, "-c", "import sys; sys.stdout.buffer.write('한글 ok'.encode())"], 30, 1000)
    assert out.decode() == "한글 ok"


def test_run_process_stops_at_the_time_limit():
    with pytest.raises(OL.Unavailable, match="답하지 않아"):
        OL.run_process([sys.executable, "-c", "import time; time.sleep(30)"], 1, 1000)


def test_run_process_stops_at_the_output_limit():
    with pytest.raises(OL.Unavailable, match="한도"):
        OL.run_process([sys.executable, "-c", "while True: print('x' * 1000, flush=True)"], 30, 20_000)


def test_run_process_without_the_program_says_so_in_korean():
    with pytest.raises(OL.Unavailable) as caught:
        OL.run_process(["/nonexistent/powershell.exe"], 5, 100)
    assert str(caught.value) == OL.NO_POWERSHELL


# --- parsing --------------------------------------------------------------------------------------

def test_parse_keeps_korean_and_ignores_noise():
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "분기 실적 보고", 1, "매출이 늘었습니다", att=[["견적서.pdf", 2 << 20]])
    found = OL.parse(outlook(OL.command(OL.script("items", folder=INBOX, store_id=STORE)), 1, 1))
    assert found.noise == 1 and found.error is None and found.end["emitted"] == 1
    assert found.items[0]["subject"] == "분기 실적 보고" and found.items[0]["body"] == "매출이 늘었습니다"


def test_parse_falls_back_to_the_code_page(monkeypatch):
    monkeypatch.setattr(shellfind, "code_pages", lambda windows: ["cp949"])
    data = json.dumps({"t": "f", "id": INBOX, "name": "받은 편지함"}, ensure_ascii=False).encode("cp949")
    assert OL.parse(data).folders[0]["name"] == "받은 편지함"


def test_parse_reads_bad_values_as_empty():
    found = OL.parse(b'{"t":"f","id":"5x","count":-3,"unread":"x","name":["a"]}\n{"t":"end","items":true}\n')
    assert found.folders[0]["id"] == "" and found.folders[0]["count"] == 0 and found.folders[0]["name"] == ""


@pytest.mark.parametrize("code, text", [("not_running", "실행 중이 아닙니다"), ("new_outlook", "새 Outlook"),
                                        ("com", "연결하지 못했습니다"), ("anything", "연결하지 못했습니다")])
def test_script_errors_are_unavailable_in_korean(code, text):
    run = lambda argv, timeout, limit: json.dumps({"t": "e", "code": code, "msg": "Access is denied"}).encode()  # noqa: E731
    with pytest.raises(OL.Unavailable, match=text) as caught:
        OL.call("folders", run)
    assert "denied" not in str(caught.value)
    if code == "new_outlook":
        for word in ("COM", ".eml", ".msg", "폴더", "클래식 Outlook"):
            assert word in str(caught.value)


def test_an_unfinished_answer_is_not_taken_as_complete():
    run = lambda argv, timeout, limit: b'{"t":"d","id":"AB"}\n'  # noqa: E731
    with pytest.raises(OL.Unavailable, match="끝나지 않았습니다"):
        OL.call("ids", run, folder=INBOX, store_id=STORE)


# --- ids and times --------------------------------------------------------------------------------

def test_a_pst_entry_id_gives_its_node_id_and_others_a_stable_hash():
    assert OL.ident(pst_entry(0x200024)) == 0x200024 == OL.ident(pst_entry(0x200024).lower())
    one = OL.ident(EXCHANGE)
    assert one == OL.ident(EXCHANGE.lower()) and 0 < one < 1 << 63
    assert OL.ident(pst_entry(0x200024), pst_ids=False) == OL.hashed(pst_entry(0x200024)) != 0x200024
    flagged = "01000000" + pst_entry(7)[8:]  # short-term flags: not a PST node id
    assert OL.ident(flagged) == OL.hashed(flagged)


def test_times():
    assert OL.filetime_of("2026-03-02T09:30:00+09:00") == OL.filetime_of("2026-03-02T00:30:00.0000000Z")
    assert OL.filetime_of(None) is None and OL.filetime_of("어제") is None
    assert OL.net_ticks(dt.datetime(1, 1, 2, tzinfo=dt.timezone.utc)) == 864_000_000_000


# --- folders --------------------------------------------------------------------------------------

def test_folder_listing_and_the_default_choice_by_outlook_roles():
    found = OL.list_folders(None, Outlook())
    by_name = {f["name"]: f for f in found["folders"]}
    assert by_name["프로젝트"]["path"] == "받은 편지함/프로젝트" and by_name["받은 편지함"]["role"] == "inbox"
    defaults = sorted(f["name"] for f in found["folders"] if f["default"])
    assert defaults == ["받은 편지함", "보낸 편지함", "프로젝트"]
    assert by_name["지운 편지함"]["blocked"] and by_name["예전 것"]["blocked"] and by_name["정크 메일"]["blocked"]
    assert not by_name["Deleted Items"]["blocked"]  # a folder only named so is not Outlook's Deleted Items
    assert not by_name["일정"]["mail"]


def test_a_path_bound_source_reads_only_its_open_archive(tmp_path):
    outlook = Outlook()
    path = r"C:\Users\name\Outlook\보관 파일.pst"
    entry = {**ENTRY, "outlook_file": path}
    outlook.add(NAMED_TRASH, 0x901, "보관 폴더 메일", 1)
    calls = []

    def read(argv, timeout, limit):
        script = base64.b64decode(argv[7]).decode("utf-16-le")
        encoded = base64.b64encode(path.encode()).decode()
        assert f"FromBase64String('{encoded}')" in script
        assert "$store.FilePath" in script
        assert "OrdinalIgnoreCase" in script
        assert "MatchesFile $folder.Store" in script
        calls.append(Outlook.values(argv))
        return outlook(argv, timeout, limit)

    result = sync(tmp_path, read, entry)
    assert result["summary"]["mails"] == 1
    assert result["rel"] == "Outlook/보관 파일.pst"
    assert NAMED_TRASH in {call["folder"] for call in calls}
    assert not {DELETED, OLD_TRASH, JUNK, CALENDAR} & {call["folder"] for call in calls}

    def closed(*_):
        return b'{"t":"e","code":"file_not_open"}\n'

    result = sync(tmp_path, closed, entry)
    assert result["load"] and result["summary"]["mails"] == 1
    assert OL.FILE_NOT_OPEN in result["summary"]["reason"]


def test_an_archive_can_contain_mail_at_its_root(tmp_path):
    outlook = Outlook()
    outlook.add(ROOT, 0xEE01, "최상위에 들어 있는 메일", 1)
    entry = {**ENTRY, "outlook_file": r"C:\archive.pst", "folders": [ROOT]}
    result = sync(tmp_path, outlook, entry)
    assert result["summary"]["mails"] == 1
    assert [call["folder"] for call in outlook.items_calls()] == [ROOT]


def test_chosen_folders_never_take_deleted_or_junk():
    listing = OL.list_folders(None, Outlook())
    picked, missing = OL.chosen(listing, {"folders": [INBOX, DELETED, OLD_TRASH, JUNK, NAMED_TRASH, "ABCD"]})
    assert sorted(f["name"] for f in picked) == ["Deleted Items", "받은 편지함"] and missing == 1
    default, _ = OL.chosen(listing, {})
    assert sorted(f["name"] for f in default) == ["받은 편지함", "보낸 편지함", "프로젝트"]


def test_settings_are_checked():
    assert OL.settings({"folders": [INBOX.lower()], "months": 6, "attachments": True}) == {
        "folders": [INBOX], "months": 6, "since": None, "attachments": True}
    assert OL.settings({"since": "2025-01-01"}) == {"since": "2025-01-01", "months": None}
    assert OL.settings({"folders": None}) == {"folders": None}
    for bad in ({"months": 0}, {"months": "6"}, {"since": "2025-13-01"}, {"since": "어제"}, {"folders": ["x'"]},
                {"attachments": "yes"}, {"months": 3, "since": "2025-01-01"}):
        with pytest.raises(ValueError, match="설정이 올바르지 않습니다"):
            OL.settings(bad)


def test_the_window():
    twelve = OL.since_of({}, NOW)
    assert twelve == OL.net_ticks(dt.datetime(2025, 12, 16).astimezone())
    assert OL.since_of({"months": 1}, NOW) == OL.net_ticks(dt.datetime(2026, 11, 16).astimezone())
    assert OL.since_of({"since": "2024-02-29"}, NOW) == OL.net_ticks(dt.datetime(2024, 2, 29).astimezone())
    assert OL.since_of({"months": 1}, dt.datetime(2026, 3, 31, 12, tzinfo=dt.timezone.utc)) == \
        OL.net_ticks(dt.datetime(2026, 2, 28).astimezone())


# --- a sync ---------------------------------------------------------------------------------------

def test_a_first_sync_reads_in_batches_like_a_data_file(tmp_path):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "분기 실적 보고", 1, "매출 보고\npassword: hunter2secret", att=[["견적서.pdf", 2 << 20]])
    for n in range(2, 6):
        outlook.add(INBOX, 0x200024 + n * 32, f"메일 {n}", n)
    outlook.add(PROJECT_SUB, 0x300024, "프로젝트 일정", 1)
    outlook.add(SENT, 0x400024, "보낸 답장", 1)
    outlook.add(DELETED, 0x500024, "지운 것", 1)
    outlook.add(JUNK, 0x600024, "광고", 1)
    events = []
    result = sync(tmp_path / "m", outlook, report=events.append)
    assert result["load"] and result["rel"] == "Outlook/전체" and result["summary"]["state"] == "synced"
    assert result["summary"]["mails"] == 7 and result["summary"]["new"] == 7 and result["summary"]["folders"] == 3
    calls = outlook.items_calls()
    assert [c["folder"] for c in calls] == [INBOX] * 3 + [PROJECT_SUB, SENT]  # 5 in batches of 2; no Deleted, no Junk
    assert all(c["batch"] == 2 and c["data"] == 0 for c in calls)
    assert calls[0]["mark"] == 0 and calls[1]["mark"] == outlook.items[INBOX][1]["mt"] and calls[1]["at"] == 1
    con, loader = loaded(tmp_path / "m")
    paths = sorted(p for p, in con.execute("SELECT path FROM docs.files").fetchall())
    assert any(p.startswith("Outlook/전체/받은 편지함/프로젝트/") for p in paths)
    assert any(p.startswith("Outlook/전체/받은 편지함/2026-11-16 분기 실적 보고 #") for p in paths), paths
    text = "\n".join(c for c, in con.execute("SELECT content FROM docs.chunks").fetchall())
    assert "보낸 사람: 김철수 <kim@example.com>" in text and "견적서.pdf (2.0MB)" in text
    assert "hunter2secret" not in text and "지운 것" not in text and "광고" not in text
    rows = con.execute(f"SELECT subject, folder FROM raw.{loader.tables[0]['table']} ORDER BY subject").fetchall()
    assert ("보낸 답장", "보낸 편지함") in rows
    shown = [e["name"] for e in events if e["stage"] == "item"]
    assert shown and re.fullmatch(r"폴더 1/3 · 0/7통 · 받은 편지함", shown[0])
    assert any(e["stage"] == "load" and e["unit"] == "folder" and e["total"] == 3 for e in events)
    assert shown[-1] == "폴더 3/3 · 7/7통"


def test_the_next_sync_asks_only_for_newer_items(tmp_path):
    outlook = Outlook()
    for n in range(1, 4):
        outlook.add(INBOX, 0x200024 + n * 32, f"메일 {n}", n)
    sync(tmp_path / "m", outlook)
    last = max(r["mt"] for r in outlook.items[INBOX])
    outlook.calls.clear()
    again = sync(tmp_path / "m", outlook)
    inbox = [c for c in outlook.items_calls() if c["folder"] == INBOX]
    assert len(inbox) == 1 and inbox[0]["mark"] == last and inbox[0]["at"] == 1
    assert again["summary"]["new"] == 0 and again["summary"]["mails"] == 3
    outlook.add(INBOX, 0x200024 + 2 * 32, "메일 2 고침", 10)  # changed in Outlook: a later change time
    outlook.add(INBOX, 0x900024, "새 메일", 11)
    third = sync(tmp_path / "m", outlook)
    assert third["summary"]["new"] == 1 and third["summary"]["modified"] == 1 and third["summary"]["mails"] == 4
    assert any("메일 2 고침" in p for p in subjects(tmp_path / "m"))


def test_many_changes_in_one_second_are_split_without_rereading(tmp_path):
    outlook = Outlook()
    for n in range(7):
        outlook.add(INBOX, 0x200024 + n * 32, f"같은 시각 {n}", 0)
    result = sync(tmp_path / "m", outlook, limits=OL.Limits(batch=2, hard=3, pause=0))
    calls = [c for c in outlook.items_calls() if c["folder"] == INBOX]
    assert [c["at"] for c in calls] == [0, 3, 6]
    assert result["summary"]["new"] == 7


def test_an_interrupted_sync_goes_on_from_the_last_committed_batch(tmp_path):
    outlook = Outlook()
    for n in range(1, 6):
        outlook.add(INBOX, 0x200024 + n * 32, f"메일 {n}", n)
    outlook.fail_at = 2
    first = sync(tmp_path / "m", outlook)
    assert first["load"] and first["summary"]["state"] == "locked" and "답하지 않아" in first["notes"][0]
    assert first["summary"]["mails"] == 2
    outlook.fail_at = None
    outlook.calls.clear()
    second = sync(tmp_path / "m", outlook)
    calls = [c for c in outlook.items_calls() if c["folder"] == INBOX]
    assert calls[0]["mark"] == outlook.items[INBOX][1]["mt"]  # from the persisted watermark
    assert second["summary"]["new"] == 3 and second["summary"]["mails"] == 5


def test_cancel_between_batches_keeps_what_was_committed(tmp_path):
    outlook = Outlook()
    for n in range(1, 6):
        outlook.add(INBOX, 0x200024 + n * 32, f"메일 {n}", n)
    asked = []

    def check():
        asked.append(1)
        if len(asked) == 3:  # before the folder, after batch 1, after batch 2
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        sync(tmp_path / "m", outlook, check=check)
    assert len(outlook.items_calls()) == 2
    outlook.calls.clear()
    result = sync(tmp_path / "m", outlook)
    assert outlook.items_calls()[0]["mark"] == outlook.items[INBOX][3]["mt"] and result["summary"]["new"] == 1


def test_outlook_closed_keeps_what_was_read(tmp_path):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "메일", 1)
    sync(tmp_path / "m", outlook)
    outlook.down = True
    result = sync(tmp_path / "m", outlook)
    assert result["load"] and result["summary"]["state"] == "locked" and "실행 중이 아닙니다" in result["notes"][0]
    assert len(subjects(tmp_path / "m")) == 1


def test_the_date_window(tmp_path):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "최근", 1)
    outlook.add(INBOX, 0x200044, "오래된", 2, received=NOW - dt.timedelta(days=400))
    sync(tmp_path / "m", outlook)
    assert outlook.items_calls()[0]["since"] == OL.since_of({}, NOW)
    assert [p.split("/")[-1].split(" #")[0] for p in subjects(tmp_path / "m")] == ["2026-11-16 최근"]
    outlook.calls.clear()
    wide = sync(tmp_path / "m", outlook, {**ENTRY, "since": "2025-01-01"})  # a wider window: read again
    assert outlook.items_calls()[0]["mark"] == 0 and wide["summary"]["mails"] == 2
    narrow = sync(tmp_path / "m", outlook, {**ENTRY, "since": "2026-01-01"})
    assert narrow["summary"]["mails"] == 1
    assert all("오래된" not in subject for subject in subjects(tmp_path / "m"))
    all_dates = sync(tmp_path / "m", outlook, {**ENTRY, "all_dates": True})
    assert all_dates["summary"]["mails"] == 2


@pytest.fixture
def powershell_archive(tmp_path, monkeypatch, request):
    executable = os.environ.get("ASKDB_TEST_POWERSHELL") or (OL.powershell() if sys.platform == "win32" else shutil.which("pwsh"))
    if not executable or not Path(executable).is_file():
        pytest.skip("PowerShell is needed to exercise the production script with fixture objects")
    data_file = tmp_path / "archive.pst"
    data_file.touch()
    monkeypatch.setenv("ASKDB_FIXTURE_COM_PATH", str(data_file))
    monkeypatch.setenv("POWERSHELL_TELEMETRY_OPTOUT", "1")
    stub = (Path(__file__).parent / "data" / "outlook-live-fixture.ps1").read_text(encoding="utf-8")
    if getattr(request, "param", None) == "unavailable_child":
        stub = stub.replace("param($i) $this.Rows[$i - 1]",
                            "param($i) if ($this.Rows[$i - 1].EntryID -eq 'BB02') { throw 'Offline' }; $this.Rows[$i - 1]")
    script = tmp_path / "fixture.ps1"
    process = OL.run_process

    def run(argv, timeout, limit):
        contents = base64.b64decode(argv[-1]).decode("utf-16-le")
        script.write_text(stub.rstrip() + "\n" + contents, encoding="utf-8-sig")
        return process([executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                       timeout, limit)

    monkeypatch.setattr(OL, "run_process", run)
    monkeypatch.setattr(OL, "on_windows", lambda: True)
    return data_file


@pytest.mark.parametrize("powershell_archive", ["unavailable_child"], indirect=True)
def test_real_powershell_script_reports_an_unavailable_subfolder(powershell_archive):
    with pytest.raises(OL.Unavailable, match="폴더 목록"):
        OL.list_folders(file_path=str(powershell_archive))


def test_real_powershell_script_syncs_a_non_exchange_pst(tmp_path, powershell_archive):
    data_file = powershell_archive
    listing = OL.list_folders(file_path=str(data_file))
    assert [s["id"] for s in listing["stores"]] == ["AAAA"]
    assert {f["id"] for f in listing["folders"]} == {"AA01", "BB01", "BB02"}
    project = project_at(tmp_path)
    configured = sources.add_outlook_live(project, consent=True, file_path=str(data_file),
                                         options={"folders": ["BB01"], "since": "2026-01-01"})
    result = build_warehouse(project, pull=False, strict=False, progress=None)
    assert result["docs"] == 1
    for term, count in (("chosenfixtureterm", 1), ("oldfixtureterm", 0), ("excludedfixtureterm", 0)):
        assert run_query(project.warehouse, f"SELECT count(*) FROM docs.search('{term}')", 10)["rows"] == [[count]]
    summary = M.summary_of(M.store_paths(project.root / M.STORE_DIR, configured["name"], "Outlook/archive.pst")[1])
    assert summary["state"] == "synced" and summary["mails"] == 1


def test_older_outlook_mail_can_be_recovered_after_zero_results(tmp_path, monkeypatch, powershell_archive):
    from askdb import mail_view

    monkeypatch.setenv("ASKDB_FIXTURE_OLD_MAIL", "508")
    project = project_at(tmp_path)
    source = sources.add_outlook_live(project, consent=True, file_path=str(powershell_archive),
                                      options={"folders": ["BB01"], "since": "2026-01-01"})["name"]
    receipt = M.store_paths(project.root / M.STORE_DIR, source, "Outlook/archive.pst")[1]
    build_warehouse(project, pull=False, strict=False, progress=None)
    first = M.summary_of(receipt)
    assert first["candidate_items"] == 508 and first["mails"] == 0
    assert "기간" in first["reason"] and mail_view.inspect(project, source, 1)["indexed"] == 0

    sources.set_outlook_live(project, source, {"all_dates": True})
    for expected_new in (508, 0):
        build_warehouse(project, pull=False, strict=False, progress=None)
        result = M.summary_of(receipt)
        assert result["candidate_items"] == result["mails"] == 508
        assert result["new"] == expected_new
        page = mail_view.inspect(project, source, 11)
        assert page["indexed"] == page["searchable"] == 508
        assert len(page["items"]) == 8 and page["after"] is None
        assert run_query(project.warehouse, "SELECT count(*) FROM docs.search('archivedfixtureterm')", 1)["rows"] == [[508]]


def test_deleted_mail_goes_after_a_check_of_the_ids(tmp_path):
    outlook = Outlook()
    for n in range(1, 4):
        outlook.add(INBOX, 0x200024 + n * 32, f"메일 {n}", n)
    sync(tmp_path / "m", outlook)
    outlook.calls.clear()
    sync(tmp_path / "m", outlook, clock=NOW + dt.timedelta(hours=1))
    assert not [c for c in outlook.calls if c["mode"] == "ids"]  # nothing went down, and not a day yet
    outlook.remove(INBOX, 0x200024 + 2 * 32)  # the count goes down: checked now
    result = sync(tmp_path / "m", outlook, clock=NOW + dt.timedelta(hours=2))
    assert [c["folder"] for c in outlook.calls if c["mode"] == "ids"] == [INBOX]
    assert result["summary"]["deleted"] == 1 and result["summary"]["mails"] == 2
    assert not any("메일 2" in p for p in subjects(tmp_path / "m"))
    outlook.calls.clear()
    sync(tmp_path / "m", outlook, clock=NOW + dt.timedelta(hours=30))  # a day later: checked again
    assert [c["folder"] for c in outlook.calls if c["mode"] == "ids"] == [INBOX]  # no local mail in the other two


def test_a_folder_no_longer_chosen_loses_its_mail(tmp_path):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "받은 것", 1)
    outlook.add(SENT, 0x400024, "보낸 것", 1)
    sync(tmp_path / "m", outlook)
    result = sync(tmp_path / "m", outlook, {**ENTRY, "folders": [INBOX]})
    assert result["summary"]["deleted"] == 1 and [p.split("/")[2] for p in subjects(tmp_path / "m")] == ["받은 편지함"]


def test_attachment_text_only_when_opted_in(tmp_path):
    outlook = Outlook()
    text = base64.b64encode("첨부 안의 계약 조건 secretword".encode()).decode()
    outlook.add(INBOX, 0x200024, "계약서", 1, att=[["조건.txt", 100, text], ["큰파일.pdf", 20 << 20, ""],
                                                    ["사진.png", 10]])
    sync(tmp_path / "off", outlook)
    assert outlook.items_calls()[0]["data"] == 0
    con, _ = loaded(tmp_path / "off")
    assert "계약 조건" not in "\n".join(c for c, in con.execute("SELECT content FROM docs.chunks").fetchall())
    outlook.calls.clear()
    read = []
    result = sync(tmp_path / "on", outlook, {**ENTRY, "attachments": True},
                  read_attachment=lambda name, data: read.append(name) or OL.attachment_text(name, data))
    assert outlook.items_calls()[0]["data"] == OL.Limits().data_count and read == ["조건.txt"]
    con, _ = loaded(tmp_path / "on")
    body = "\n".join(c for c, in con.execute("SELECT content FROM docs.chunks").fetchall())
    assert "[첨부 조건.txt]" in body and "첨부 안의 계약 조건" in body and "사진.png" in body
    assert any(OL.ATTACH_NOT_READ in note for note in result["notes"])  # the one Outlook did not give


def test_attachment_text_is_capped(tmp_path):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "긴 첨부", 1, att=[["긴.txt", 100, base64.b64encode(("가" * 500).encode()).decode()]])
    sync(tmp_path / "m", outlook, {**ENTRY, "attachments": True}, limits=OL.Limits(batch=2, pause=0, data_chars=50))
    con, _ = loaded(tmp_path / "m")
    body = "\n".join(c for c, in con.execute("SELECT content FROM docs.chunks").fetchall())
    assert "가" * 50 in body and "가" * 51 not in body


def test_attachment_reading_failures_are_korean(tmp_path):
    with pytest.raises(ValueError, match="첨부 내용을 읽지 못했습니다"):
        OL.attachment_text("a.pdf", b"not a pdf at all")
    with pytest.raises(ValueError, match="첨부 내용을 읽지 못했습니다"):
        OL.attachment_text("a.exe", b"MZ")


@pytest.mark.parametrize("entry, windows, text", [({**ENTRY, "consent": False}, True, "동의"),
                                                  ({**ENTRY, "consent_at": None}, True, "동의"),
                                                  (ENTRY, False, "Windows")])
def test_no_process_without_consent_or_off_windows(tmp_path, entry, windows, text):
    outlook = Outlook()
    with pytest.raises(OL.Refused, match=text):
        OL.sync(tmp_path / "m", "outlook", entry, run=outlook, windows=windows)
    assert outlook.calls == [] and not (tmp_path / "m").exists()


def test_a_store_that_cannot_be_written_is_said_in_korean(tmp_path):
    (tmp_path / "m").write_text("a file where the folder should be")
    with pytest.raises(RuntimeError) as caught:
        sync(tmp_path / "m", Outlook())
    assert str(caught.value) == OL.STORE_FAILED


# --- the source -----------------------------------------------------------------------------------

def project_at(tmp_path) -> Project:
    (tmp_path / "proj").mkdir()
    project = Project(tmp_path / "proj")
    project.init()
    return project


def test_adding_needs_consent_and_windows_and_takes_settings(tmp_path):
    project = project_at(tmp_path)
    with pytest.raises(SystemExit, match="동의"):
        sources.add_outlook_live(project, consent=False, windows=True)
    with pytest.raises(SystemExit, match="Windows"):
        sources.add_outlook_live(project, consent=True, windows=False)
    with pytest.raises(SystemExit, match="설정이 올바르지 않습니다"):
        sources.add_outlook_live(project, consent=True, windows=True, options={"months": 999})
    assert project.load()["sources"] == []
    entry = sources.add_outlook_live(project, "  개인   폴더 ", consent=True, windows=True,
                                     options={"folders": [INBOX], "months": 6})
    assert entry["store"] == "개인 폴더" and entry["folders"] == [INBOX] and entry["months"] == 6
    assert OL.consented(entry)
    changed = sources.set_outlook_live(project, entry["name"], {"since": "2025-01-01", "folders": None,
                                                                "attachments": True})
    assert changed["since"] == "2025-01-01" and "months" not in changed and "folders" not in changed
    assert project.load()["sources"][0]["attachments"] is True
    with pytest.raises(SystemExit, match="이미"):
        sources.add_outlook_live(project, "개인 폴더", consent=True, windows=True)


def test_a_build_reads_it_and_removing_forgets_it(tmp_path, monkeypatch):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "분기 실적 메일", 1, "매출 보고 secretmailword")
    monkeypatch.setattr(OL, "on_windows", lambda: True)
    monkeypatch.setattr(OL, "run_process", outlook)
    monkeypatch.setattr(OL.time, "sleep", lambda s: None)
    project = project_at(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# 문서\n", encoding="utf-8")
    sources.add(project, str(tmp_path / "docs"))
    entry = sources.add_outlook_live(project, consent=True)
    build_warehouse(project, pull=False, strict=False, progress=None)
    rows = run_query(project.warehouse, "SELECT source, count(*) FROM docs.files GROUP BY 1 ORDER BY 1", 10)["rows"]
    assert rows == [["docs", 1], [entry["name"], 1]]
    hit = run_query(project.warehouse, "SELECT count(*) FROM docs.chunks WHERE content LIKE '%secretmailword%'", 10)
    assert hit["rows"] == [[1]]
    summary = M.summary_of(M.store_paths(project.root / M.STORE_DIR, entry["name"], "Outlook/전체")[1])
    assert summary["mails"] == 1 and summary["state"] == "synced"
    build_warehouse(project, pull=False, strict=False, progress=None)
    sources.remove(project, entry["name"])
    assert not list((project.root / M.STORE_DIR).iterdir())


def test_a_build_off_windows_runs_nothing(tmp_path, monkeypatch):
    outlook = Outlook()
    monkeypatch.setattr(OL, "run_process", outlook)
    monkeypatch.setattr(OL, "on_windows", lambda: False)
    project = project_at(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# 문서\n", encoding="utf-8")
    sources.add(project, str(tmp_path / "docs"))
    config = project.load()
    config["sources"].append(dict(ENTRY))
    project.save(config)
    build_warehouse(project, pull=False, strict=False, progress=None)
    assert outlook.calls == []
    skipped = run_query(project.warehouse, "SELECT path, reason FROM agents.skipped WHERE source = 'outlook'", 10)
    assert skipped["rows"] == [["Outlook/전체", OL.NOT_WINDOWS]]


def test_the_api(tmp_path, monkeypatch):
    from test_web import client, post

    outlook = Outlook()
    monkeypatch.setattr(OL, "run_process", outlook)
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "p"}).status_code == 201
        refused = post(c, "/api/projects/p/sources/outlook-live/folders", {"consent": False})
        assert refused.status_code == 400 and "동의" in refused.json()["error"] and outlook.calls == []
        monkeypatch.setattr(OL, "on_windows", lambda: False)
        off = post(c, "/api/projects/p/sources", {"type": "outlook-live", "consent": True})
        assert off.status_code == 400 and "Windows" in off.json()["error"]
        assert post(c, "/api/projects/p/sources/outlook-live/folders", {"consent": True}).status_code == 400
        monkeypatch.setattr(OL, "on_windows", lambda: True)
        outlook.counts[INBOX] = None
        listed = post(c, "/api/projects/p/sources/outlook-live/folders", {"consent": True}).json()
        assert next(f["count"] for f in listed["folders"] if f["id"] == INBOX) is None
        assert next(f["count"] for f in listed["folders"] if f["id"] == SENT) == 0
        picked = sorted(f["name"] for f in listed["folders"] if f["selected"])
        assert picked == ["받은 편지함", "보낸 편지함", "프로젝트"]
        assert next(f for f in listed["folders"] if f["name"] == "지운 편지함")["blocked"]
        bad = post(c, "/api/projects/p/sources", {"type": "outlook-live", "consent": True, "months": 0})
        assert bad.status_code == 400 and "설정" in bad.json()["error"]
        added = post(c, "/api/projects/p/sources", {"type": "outlook-live", "consent": True, "folders": [INBOX],
                                                    "months": 3})
        assert added.status_code == 201
        entry = added.json()["source"]
        assert entry["folders"] == [INBOX] and entry["months"] == 3 and entry["consent"] is True
        mine = post(c, "/api/projects/p/sources/outlook-live/folders", {"name": entry["name"]}).json()
        assert [f["name"] for f in mine["folders"] if f["selected"]] == ["받은 편지함"]
        changed = post(c, f"/api/projects/p/sources/{entry['name']}/outlook-live", {"folders": None, "attachments": True})
        assert changed.status_code == 200 and "folders" not in changed.json()["source"]
        listed = c.get("/api/projects/p").json()["sources"]
        assert listed[0]["name"] == entry["name"] and listed[0]["mailbox"] is None and listed[0]["attachments"] is True
        outlook.down = True
        closed = post(c, "/api/projects/p/sources/outlook-live/folders", {"name": entry["name"]})
        assert closed.status_code == 409 and "실행 중이 아닙니다" in closed.json()["error"]


def test_archive_path_is_saved_and_used_by_the_outlook_api(tmp_path, monkeypatch):
    from test_web import client, post

    path = tmp_path / "보관.pst"
    path.write_bytes(b"")
    monkeypatch.setattr(OL, "on_windows", lambda: True)
    outlook = Outlook()
    monkeypatch.setattr(OL, "run_process", outlook)
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "p"}).status_code == 201
        sources_url = "/api/projects/p/sources"
        request = {"type": "outlook-live", "consent": True, "outlook_file": str(path)}
        invalid = post(c, sources_url, {**request, "outlook_file": str(tmp_path)})
        assert invalid.status_code == 400
        saved = post(c, sources_url, request)
        assert saved.status_code == 201
        entry = saved.json()["source"]
        assert entry["outlook_file"] == str(path.resolve()) and "store" not in entry
        listed = post(c, sources_url + "/outlook-live/folders", {"name": entry["name"]})
        assert listed.status_code == 200
        assert {f["id"] for f in listed.json()["folders"] if f["selected"]} == {INBOX, SENT, PROJECT_SUB, NAMED_TRASH}
        assert post(c, sources_url, request).status_code == 400


# --- the add dialog -------------------------------------------------------------------------------

def test_the_add_dialog_offers_it_as_experimental_with_consent():
    text = (STATIC / "sources.js").read_text(encoding="utf-8")
    assert '"outlook-live"' in text and "Outlook 앱에서 읽기 (실험적)" in text
    assert '"data-key", "add-outlook-consent"' in text
    assert 'kind === "outlook-live" && !outlookSure.checked' in text  # 추가 stays off until the box is ticked
    for words in ("클래식 Outlook", "새 Outlook은 지원하지 않습니다", "add-outlook-as-folder", "보안 확인 창", "보내거나 지우거나 바꾸지 않고",
                  "/sources/outlook-live/folders", "/outlook-live`", "지운 편지함과 정크 메일은 읽지 않습니다"):
        assert words in text, words
    start = text.index("// --- Outlook 앱에서 읽기")
    part = text[start:text.index("// --- end Outlook 앱에서 읽기")]
    assert "h(" in part and "innerHTML" not in part and "회사" not in part


def test_empty_folders_do_not_start_a_new_process_and_missing_counts_still_read(tmp_path):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "received", 1)
    outlook.counts[INBOX] = None  # Outlook did not supply the folder count
    first = sync(tmp_path, outlook)
    assert first["summary"]["mails"] == 1
    assert [c["folder"] for c in outlook.items_calls()] == [INBOX]
    outlook.items[INBOX].clear()
    outlook.counts.clear()
    second = sync(tmp_path, outlook)
    assert second["summary"]["mails"] == 0 and second["summary"]["deleted"] == 1
    outlook.add(INBOX, 0x200044, "restored from archive", 0)
    assert sync(tmp_path, outlook)["summary"]["mails"] == 1


def test_unchanged_live_source_keeps_generation_and_still_sees_edits(tmp_path):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "original", 1)
    first = sync(tmp_path, outlook)
    assert sync(tmp_path, outlook)["token"] == first["token"]
    outlook.add(INBOX, 0x200024, "changed", 2)
    changed = sync(tmp_path, outlook)
    assert changed["summary"]["modified"] == 1 and changed["token"] != first["token"]


def test_small_messages_fit_in_one_default_roundtrip(tmp_path):
    outlook = Outlook()
    for i in range(508):
        outlook.add(INBOX, 0x200024 + 32 * i, f"message {i}", i)
    result = sync(tmp_path, outlook, limits=OL.Limits())
    assert result["summary"]["mails"] == 508
    assert len(outlook.items_calls()) == 1


def test_missing_root_count_must_not_drop_previously_read_mail(tmp_path):
    outlook = Outlook()
    outlook.add(ROOT, 0x200024, "archive", 1)
    outlook.add(INBOX, 0x200044, "received", 2)
    entry = {**ENTRY, "outlook_file": r"C:\archive.pst", "folders": [ROOT, INBOX]}
    assert sync(tmp_path, outlook, entry)["summary"]["mails"] == 2
    outlook.counts[ROOT] = None
    received = sync(tmp_path, outlook, entry)
    assert received["summary"]["mails"] == 2 and not received["summary"]["deleted"]
    assert received["notes"]
    outlook.counts.clear()
    assert sync(tmp_path, outlook, entry)["summary"]["mails"] == 2


@pytest.mark.parametrize("failure", ["broken", "deep", "missing_record", "selected_missing"])
def test_incomplete_folder_list_never_prunes_saved_mail(tmp_path, failure):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "inbox", 1)
    outlook.add(SENT, 0x400024, "sent", 2)
    entry = {**ENTRY, "folders": [INBOX, SENT]} if failure == "selected_missing" else ENTRY
    before = sync(tmp_path, outlook, entry)
    assert before["summary"]["mails"] == 2
    outlook.calls.clear()

    def incomplete(argv, timeout, limit):
        raw = outlook(argv, timeout, limit)
        if outlook.values(argv)["mode"] != "folders":
            return raw
        lines = raw.splitlines()
        end = json.loads(lines.pop())
        if failure != "missing_record":
            end["folders"] -= 1
        if failure in ("broken", "deep"):
            end[failure] = 1
        return b"\n".join([line for line in lines if SENT.encode() not in line] + [json.dumps(end).encode()])

    result = sync(tmp_path, incomplete, entry)
    assert result["summary"]["state"] == "locked" and OL.KEPT in result["summary"]["reason"]
    assert result["load"] and result["token"] == before["token"]
    assert not outlook.items_calls() and len(subjects(tmp_path)) == 2
    assert sync(tmp_path, outlook, entry)["summary"]["mails"] == 2


def test_unknown_count_is_not_zero_in_receipt_or_progress(tmp_path):
    outlook = Outlook()
    outlook.add(INBOX, 0x200024, "received", 1)
    outlook.counts[INBOX] = None
    progress = []
    result = sync(tmp_path, outlook, report=progress.append)
    assert result["summary"]["mails"] == 1
    assert result["summary"]["candidate_items"] is None
    assert all("/0통" not in event.get("name", "") for event in progress)
    outlook.counts.clear()
    assert sync(tmp_path, outlook)["summary"]["candidate_items"] == 1
