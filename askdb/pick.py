"""Path validation and file listings for askdb's browser on the server computer."""
from __future__ import annotations

import contextlib
import os
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path

from . import backends, location, osdep

MAX_FILTERS, MAX_FILTER_NAME, MAX_PATTERNS, MAX_INITIAL = 10, 60, 20, 1000
PATTERN = re.compile(r"\*\.[A-Za-z0-9]{1,10}|\*")
CHECK_SECONDS = 10.0  # a folder on a share that does not answer is "응답 없음", not a hang
LIST_LIMIT = 500  # rows per page in the selection window
LIST_SCAN_SECONDS = 3.0  # within the route's five-second budget, even on a large share
MAX_LIST_QUERY = 160
OUTLOOK = (".pst", ".ost")  # read by themselves: they may lie where no folder may be a source (web.folder_target)
BAD_FILTERS = (f"filters: {{name, patterns}} {MAX_FILTERS}개까지, 이름은 {MAX_FILTER_NAME}자 이하, "
               "패턴은 *.확장자 또는 * 입니다.")


class PickError(Exception):
    """A request this module refuses: `code` for the page, the message for the person."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


def _control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def extensions(filters) -> list[str]:
    """Checked filters ([{name, patterns: ["*.pst"]}]) as lower-case extensions without the dot; empty
    when anything goes (no filter, or `*`). Anything else wrong is a PickError."""
    given = [] if filters is None else filters
    if not isinstance(given, list) or len(given) > MAX_FILTERS:
        raise PickError(BAD_FILTERS, "bad_filters")
    found, anything = [], False
    for item in given:
        if not isinstance(item, dict):
            raise PickError(BAD_FILTERS, "bad_filters")
        label, patterns = item.get("name", ""), item.get("patterns")
        if (not isinstance(label, str) or len(label) > MAX_FILTER_NAME or not isinstance(patterns, list)
                or not 1 <= len(patterns) <= MAX_PATTERNS
                or not all(isinstance(p, str) and PATTERN.fullmatch(p) for p in patterns)):
            raise PickError(BAD_FILTERS, "bad_filters")
        for pattern in patterns:
            if pattern == "*":
                anything = True
            else:
                found.append(pattern[2:].lower())
    return [] if anything else list(dict.fromkeys(found))


# --- what a picked or typed path must be --------------------------------------------------------

TEXTS = {
    "relative": "전체 경로를 입력하세요.",
    "missing_folder": "폴더가 없습니다.",
    "missing_file": "파일이 없습니다.",
    "not_dir": "폴더가 아닙니다.",
    "not_file": "파일이 아닙니다.",
    "system": "시스템 폴더나 보호된 폴더는 고를 수 없습니다.",
    "own": "askdb의 설정 폴더나 프로그램 폴더는 고를 수 없습니다.",
    "root": "드라이브나 홈 폴더 자체는 고를 수 없습니다. 그 안의 폴더를 고르세요.",
    "contains_blocked": "보호된 폴더를 품고 있는 폴더는 고를 수 없습니다. 더 안쪽 폴더를 고르세요.",
    "timeout": "응답 없음: 확인하는 데 너무 오래 걸립니다. 연결을 확인하세요.",
}
PURPOSES = ("source", *location.PURPOSES)


def _why(exc: OSError) -> str:
    return {13: "권한이 없습니다", 1: "권한이 없습니다", 2: "없습니다", 20: "폴더가 아닙니다"}.get(
        exc.errno or 0) or exc.strerror or type(exc).__name__


def _within(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b)


def own_roots() -> list[Path]:
    """askdb's own folders: its settings, and the installed program (and its bundled data)."""
    found = []
    for item in (backends.settings_path().parent, osdep.program_dir(), osdep.bundled_dir()):
        if item is not None:
            with contextlib.suppress(OSError, RuntimeError):
                found.append(Path(item).resolve())
    return found


def _readable(real: Path, folder: bool) -> str | None:
    """Why `real` cannot be read, or None."""
    if not os.access(real, os.R_OK):
        return "권한이 없습니다"
    try:
        if folder:
            with os.scandir(real) as entries:
                next(entries, None)
        else:
            with open(real, "rb") as handle:
                handle.read(1)
    except OSError as exc:
        return _why(exc)
    return None


def _survey(typed: Path, want: str, purpose: str | None) -> dict:
    """The file-system part of `check_path` (it may hang on a dead share: run with a time limit)."""
    out = {"problems": [], "warnings": [], "kind": "missing", "path": str(typed)}

    def problem(code: str, text: str | None = None) -> None:
        if all(item["code"] != code for item in out["problems"]):
            out["problems"].append({"code": code, "text": text or TEXTS[code]})

    def warn(code: str, text: str) -> None:
        if all(item["code"] != code for item in out["warnings"]):
            out["warnings"].append({"code": code, "text": text})

    try:
        real = typed.resolve()
    except (OSError, RuntimeError):
        problem("missing_folder" if want == "folder" else "missing_file")
        return out
    out["path"] = str(real)
    try:
        exists = real.exists()
        is_dir = exists and real.is_dir()
    except OSError:
        exists = is_dir = False
    if not exists:
        problem("missing_folder" if want == "folder" else "missing_file")
    else:
        out["kind"] = "folder" if is_dir else "file"
        if want == "folder" and not is_dir:
            problem("not_dir")
        elif want == "file" and is_dir:
            problem("not_file")
        reason = _readable(real, is_dir)
        if reason:
            problem("unreadable", f"읽을 수 없습니다 ({reason}).")
    outlook = out["kind"] == "file" and real.suffix.lower() in OUTLOOK
    blocked = osdep.blocked_roots()
    if any(_within(real, root) for root in location.system_roots()) or (
            not outlook and any(_within(real, root) for root in blocked)):
        problem("system")
    if any(_within(real, root) for root in own_roots()):
        problem("own")
    if out["kind"] == "folder" and purpose == "source":
        with contextlib.suppress(OSError, RuntimeError):
            home = Path.home().resolve()
            if real.parent == real or real == home or home.is_relative_to(real):
                problem("root")
        if any(root.is_relative_to(real) and root != real for root in blocked):
            problem("contains_blocked")
    if osdep.windows_paths() and len(str(real)) >= osdep.MAX_PATH:
        warn("long", f"경로가 깁니다 (Windows {osdep.MAX_PATH}자 제한). 안의 파일을 읽지 못할 수 있습니다.")
    with contextlib.suppress(OSError):
        if any(osdep.is_link(part) for part in (typed, *typed.parents) if part.parent != part and os.path.lexists(part)):
            warn("link", f"바로 가기(링크)를 거친 경로입니다. 실제 위치: {osdep.display_path(real)}")
    place = real if out["kind"] == "folder" else real.parent
    if exists:
        with contextlib.suppress(OSError):
            for item in location.warnings_of(place):
                warn(item["code"], item["text"])
    if exists and is_dir and purpose in location.PURPOSES:
        report = location.check(str(real), purpose, None)
        for item in report["problems"]:
            problem(item["code"], item["text"])
        for item in report["warnings"]:
            warn(item["code"], item["text"])
    return out


def check_path(path, want: str = "either", purpose: str | None = None, project_sources=None,
               names: str | None = None, timeout: float = CHECK_SECONDS) -> dict:
    """Every rule about a path the person picked or typed, as a report:
    {"path", "display", "kind": folder|file|missing, "problems", "warnings", "duplicate"}.
    `names` is the system whose file-name rules apply (this one; tests name "windows");
    `project_sources` are the paths already added, for `duplicate`."""
    kind = osdep.os_kind()
    names = names or kind
    if want not in ("folder", "file", "either"):
        raise PickError("want 은 folder, file, either 중 하나입니다.", "bad_want")
    if purpose is not None and purpose not in PURPOSES:
        raise PickError(f"purpose 는 {', '.join(PURPOSES)} 중 하나입니다.", "bad_purpose")
    raw = path if isinstance(path, str) else ""
    text = "" if len(raw) > MAX_INITIAL or _control(raw) else osdep.clean_typed(raw, kind)
    report = {"path": text, "display": osdep.display_path(text, kind), "kind": "missing", "problems": [],
              "warnings": [], "duplicate": False}
    if not text or not os.path.isabs(text) or osdep.WINDOWS and not (text.startswith("\\\\") or text[1:3] == ":\\"):
        report["problems"].append({"code": "relative", "text": TEXTS["relative"]})
        return report
    if names == "windows":
        for code, name in osdep.windows_name_problems(text):
            words = (f"Windows에서 쓸 수 없는 이름입니다: {name}" if code == "reserved"
                     else f"끝이 점이나 공백인 이름은 Windows에서 쓸 수 없습니다: {name}")
            report["problems"].append({"code": code, "text": words})
            break
    box: list[dict] = []

    def work() -> None:
        try:
            box.append(_survey(Path(text), want, purpose))
        except Exception as exc:  # never leaves the caller without an answer
            box.append({"problems": [{"code": "unreadable", "text": f"읽을 수 없습니다 ({type(exc).__name__})."}],
                        "warnings": [], "kind": "missing", "path": text})

    thread = threading.Thread(target=work, name="askdb-pick-check", daemon=True)
    thread.start()
    thread.join(timeout)
    if not box:
        report["problems"].append({"code": "timeout", "text": TEXTS["timeout"]})
        return report
    found = box[0]
    report["path"] = osdep.display_path(found["path"], kind) if found["kind"] != "missing" else text
    report["display"] = osdep.display_path(report["path"], kind)
    report["kind"] = found["kind"]
    report["problems"] += found["problems"]
    report["warnings"] = found["warnings"]
    keys = {osdep.path_key(item, kind) for item in project_sources or [] if isinstance(item, str) and item}
    report["duplicate"] = bool(keys) and (osdep.path_key(report["path"], kind) in keys
                                          or osdep.path_key(text, kind) in keys)
    return report


# --- the server file browser ----------------------------------------

def list_roots() -> list[dict]:
    """User shortcuts, drives and recent storage paths. Check a drive when it is opened."""
    home = Path.home()
    found = [{"path": str(home), "label": "홈", "group": "quick"}]
    for label, name, folder_id in (
        ("바탕 화면", "Desktop", "B4BFCC3A-DB2C-424C-B029-7FE99A87C641"),
        ("문서", "Documents", "FDD39AD0-238F-46AF-ADB4-6C85480369C7"),
        ("다운로드", "Downloads", "374DE290-123F-4565-9164-39C4925E467B"),
    ):
        redirected = osdep.known_folder(folder_id)
        if redirected or (home / name).is_dir():
            found.append({"path": str(redirected or home / name), "label": label, "group": "quick"})
    if osdep.WINDOWS:
        for variable, label in (("OneDrive", "OneDrive"), ("OneDriveCommercial", "OneDrive (회사)")):
            path = os.environ.get(variable, "")
            if os.path.isabs(path):
                found.append({"path": path, "label": label, "group": "quick"})
    found += [{**item, "group": "drive"} for item in osdep.list_roots() if item["path"] != str(home)]
    default = location.default_workspace(osdep.frozen()).parent
    if default.is_dir():
        found.append({"path": str(default), "label": default.name or str(default), "group": "quick"})
    found += [{"path": text, "label": Path(text).name or text, "group": "recent"} for text in location.read()[0]["recent"]]
    seen, roots = set(), []
    for item in found:
        key = osdep.path_key(item["path"])
        if key not in seen:
            seen.add(key)
            roots.append({**item, "display": osdep.display_path(item["path"])})
    return roots


def outlook_cache_dir() -> Path | None:
    """The Windows Outlook data directory, when it exists at the expected location."""
    local = os.environ.get("LOCALAPPDATA", "")
    if not osdep.WINDOWS or not os.path.isabs(local):
        return None
    with contextlib.suppress(OSError, RuntimeError):
        expected = Path(local).resolve() / "Microsoft" / "Outlook"
        if (not any(_within(expected, root) for root in location.system_roots())
                and expected.is_dir() and expected.resolve() == expected):
            return expected
    return None


# Slow network folders must continue the directory handle, not start another scan.
# Only interrupted listings hold handles. Each continuation is consumed once.
_scans = {}
_scans_lock = threading.Lock()


def _pause(key, entries, remaining, total):
    cursor = secrets.token_hex(16)

    def expire():
        with _scans_lock:
            held = _scans.pop(cursor, None)
        if held:
            held[1].close()

    timer = threading.Timer(120, expire)
    timer.daemon = True
    with _scans_lock:
        if len(_scans) >= 8:
            _, old, _, _, deadline = _scans.pop(next(iter(_scans)))
            deadline.cancel()
            old.close()
        _scans[cursor] = (key, entries, remaining, total, timer)
    timer.start()
    return cursor


def _resume(key, cursor):
    with _scans_lock:
        held = _scans.get(cursor) if isinstance(cursor, str) else None
        if not held or held[0] != key:
            raise PickError("목록이 만료됐습니다. 새로 고침한 뒤 다시 시도하세요.", "expired")
        del _scans[cursor]
    _, entries, remaining, total, timer = held
    timer.cancel()
    return entries, remaining, total


def list_dir(path: str | None, files: bool = False, filters=None, *,
             query: str = "", offset: int = 0, show_hidden: bool = False, cursor: str | None = None) -> dict:
    """Search the current folder, with one page of results. Protected directories are excluded.
    Hidden ordinary folders can be shown explicitly. The path is validated before every listing."""
    if not isinstance(query, str) or len(query) > MAX_LIST_QUERY or _control(query):
        raise PickError(f"검색어는 {MAX_LIST_QUERY}자 이하로 입력하세요.", "bad_query")
    if type(offset) is not int or offset < 0:
        raise PickError("목록의 시작 위치가 올바르지 않습니다.", "bad_offset")
    needle = unicodedata.normalize("NFC", query).strip().casefold()
    wanted = tuple("." + ext for ext in extensions(filters))
    cache = outlook_cache_dir() if files and wanted and all(ext in OUTLOOK for ext in wanted) else None
    if path is None:
        roots = list_roots()
        if cache is not None:
            roots.append({"path": str(cache), "display": osdep.display_path(cache), "label": "Outlook 데이터", "group": "quick"})
        return {"path": None, "display": None, "parent": None, "roots": roots, "dirs": [], "files": [],
                "truncated": False, "total": 0, "next": None}
    deadline = time.monotonic() + LIST_SCAN_SECONDS
    report = check_path(path, "folder", timeout=LIST_SCAN_SECONDS)
    folder = Path(report["path"])
    cache_only = cache is not None and folder == cache
    # Only these data files can be registered separately from AppData. The picker lists their
    # names in this one directory, with no navigation into AppData or its subfolders.
    problems = [item for item in report["problems"] if not (cache_only and item["code"] == "system")]
    if problems:
        raise PickError(problems[0]["text"], "problems")
    barred = [*location.system_roots(), *osdep.blocked_roots(), *own_roots()]
    key = (folder, files, wanted, needle, show_hidden, cache_only)
    if cursor is not None:
        entries, rows, total = _resume((key, offset), cursor)
    else:
        entries, rows, total = os.scandir(folder), [], 0
    previous = len(rows)
    truncated = True
    try:
        # Test the budget before consuming an entry. A page may contain no matches.
        while time.monotonic() < deadline:
            entry = next(entries, None)
            if entry is None:
                truncated = False
                break
            name = unicodedata.normalize("NFC", entry.name)
            if needle not in name.casefold() or (not show_hidden and name.startswith((".", "$"))):
                continue
            try:
                attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) if osdep.WINDOWS else 0
                if attrs & 0x4 or (not show_hidden and attrs & 0x2):  # Windows system / hidden attributes
                    continue
                link = osdep.is_link(entry.path)
                if entry.is_dir():
                    if cache_only or (not link and any(_within(folder / entry.name, bar) for bar in barred)):
                        continue
                    rows.append((True, name, not link))
                elif files and not link and entry.is_file():
                    if wanted and not name.lower().endswith(wanted):
                        continue
                    rows.append((False, name, entry.stat().st_size))
            except OSError:
                continue
        rows.sort(key=lambda row: (not row[0], row[1].casefold(), row[1]))
        total += len(rows) - previous
        first = offset if cursor is None else 0
        page = rows[first:first + LIST_LIMIT]
        end = offset + len(page)
        more = truncated or end < total
        token = None
        if more and (truncated or cursor is not None):
            token = _pause((key, end), entries, rows[first + LIST_LIMIT:], total)
            entries = None
    finally:
        if entries is not None:
            entries.close()
    parent = None if cache_only or folder.parent == folder else str(folder.parent)
    return {"path": str(folder), "display": osdep.display_path(folder), "parent": parent,
            "dirs": [{"name": name, "enter": value} for is_dir, name, value in page if is_dir],
            "files": [{"name": name, "size": value} for is_dir, name, value in page if not is_dir],
            "total": total, "next": end if more else None, "truncated": truncated, "cursor": token}
