"""Paths as the person's system writes them: osdep.display_path (fixed by display_path_cases.json,
which static/app.js mirrors), clean_typed, path_key, reveal_argv and the Windows name rules."""
import json
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from askdb import osdep

CASES = json.loads((Path(__file__).parent / "display_path_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[f"{c['kind']}:{c['in']}" for c in CASES])
def test_display_path_cases(case):
    assert osdep.display_path(case["in"], case["kind"], case.get("home"), case.get("tilde", False)) == case["out"]


def test_display_path_takes_path_objects_and_none():
    assert osdep.display_path(None, "mac") == ""
    assert osdep.display_path(PurePosixPath("/Users/kim/자료/"), "mac") == "/Users/kim/자료"
    assert osdep.display_path(PureWindowsPath("C:/Users/kim/"), "windows") == "C:\\Users\\kim"
    assert osdep.display_path("\\\\", "windows") == "\\\\"
    assert osdep.display_path("\\", "windows") == "\\"


def test_display_path_keeps_case_and_unicode_form():
    nfd = unicodedata.normalize("NFD", "/Users/kim/한글")
    assert osdep.display_path(nfd, "mac") == nfd
    assert osdep.display_path("C:\\Users\\KIM", "windows") == "C:\\Users\\KIM"


def test_clean_typed_strips_quotes_spaces_and_separators():
    assert osdep.clean_typed('  "C:/Users/이름/문서/"  ', "windows") == "C:\\Users\\이름\\문서"
    assert osdep.clean_typed("'/Users/kim/a b/'", "mac") == "/Users/kim/a b"
    assert osdep.clean_typed("~/자료", "linux") == str(Path.home()) + "/자료"
    assert osdep.clean_typed("~", "mac") == str(Path.home())
    assert osdep.clean_typed("~\\x", "windows") == "~\\x"  # no ~ on Windows
    assert osdep.clean_typed('"', "mac") == '"'  # one quote alone is not a pair
    nfd = unicodedata.normalize("NFD", "/Users/kim/한글")
    assert osdep.clean_typed(nfd, "mac") == unicodedata.normalize("NFC", nfd)


def test_path_key_compares_spellings():
    nfc, nfd = "/Users/kim/한글", unicodedata.normalize("NFD", "/Users/kim/한글")
    assert nfc != nfd and osdep.path_key(nfc, "mac") == osdep.path_key(nfd + "/", "mac")
    assert osdep.path_key("C:\\Users\\Kim\\", "windows") == osdep.path_key("c:/users/KIM", "windows")
    assert osdep.path_key("/Users/Kim", "linux") != osdep.path_key("/Users/kim", "linux")


def test_os_kind(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", True)
    assert osdep.os_kind() == "windows"
    monkeypatch.setattr(osdep, "WINDOWS", False)
    monkeypatch.setattr(osdep.sys, "platform", "darwin")
    assert osdep.os_kind() == "mac"
    monkeypatch.setattr(osdep.sys, "platform", "linux")
    assert osdep.os_kind() == "linux"


def test_reveal_argv_per_system(monkeypatch):
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    assert osdep.reveal_argv("C:/Users/kim/a.xlsx", "windows") == ["C:\\Windows\\explorer.exe", "/select,",
                                                                    "C:\\Users\\kim\\a.xlsx"]
    assert osdep.reveal_argv("C:\\Users\\kim", "windows", select=False) == ["C:\\Windows\\explorer.exe", "C:\\Users\\kim"]
    assert osdep.reveal_argv("/Users/kim/a.xlsx", "mac") == ["/usr/bin/open", "-R", "/Users/kim/a.xlsx"]
    assert osdep.reveal_argv("/Users/kim", "mac", select=False) == ["/usr/bin/open", "/Users/kim"]
    assert osdep.reveal_argv("/home/kim/a.xlsx", "linux") == ["xdg-open", "/home/kim"]
    assert osdep.reveal_argv("/home/kim", "linux", select=False) == ["xdg-open", "/home/kim"]
    assert osdep.reveal_argv("/a; rm -rf ~", "mac") == ["/usr/bin/open", "-R", "/a; rm -rf ~"]  # one argument


def test_reveal_keeps_starting_the_file_manager(monkeypatch):
    started = []
    monkeypatch.setattr(osdep.subprocess, "Popen", lambda argv, **kwargs: started.append(argv))
    monkeypatch.setattr(osdep, "os_kind", lambda: "mac")
    osdep.reveal("/Users/kim/a.xlsx")
    assert started == [["/usr/bin/open", "-R", "/Users/kim/a.xlsx"]]


@pytest.mark.parametrize("name,code", [("CON", "reserved"), ("con.txt", "reserved"), ("Nul", "reserved"),
                                       ("COM1", "reserved"), ("lpt9.log", "reserved"), ("AUX .txt", "reserved"),
                                       ("폴더.", "trailing"), ("폴더 ", "trailing"), ("COM10", None),
                                       ("CONSOLE", None), ("자료", None), (".", None), ("..", None)])
def test_windows_name_rules(name, code):
    assert osdep.windows_name_problem(name) == code


def test_windows_name_problems_skip_drive_and_share():
    assert osdep.windows_name_problems("C:\\Users\\kim\\CON\\a.") == [("reserved", "CON"), ("trailing", "a.")]
    assert osdep.windows_name_problems("\\\\NUL\\share\\ok") == []
    assert osdep.windows_name_problems("D:\\") == []
