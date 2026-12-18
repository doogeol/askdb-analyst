#!/usr/bin/env python3
"""Release notes: check them against docs/release-notes-TEMPLATE.md, fill the download table,
render the text for `gh release edit <tag> --notes-file -`. Standard library only (Python 3.11+).

    python scripts/release_notes.py check docs/release-notes-0.8.4.md [...]
    python scripts/release_notes.py check --template docs/release-notes-TEMPLATE.md
    python scripts/release_notes.py fill-assets docs/release-notes-0.8.4.md --assets assets.json [--out f]
    python scripts/release_notes.py render docs/release-notes-0.8.4.md [--assets assets.json]

`--assets` takes the JSON of `gh release view <tag> --json assets` (a file, or `-` for stdin).

Rules (also written in the template):
- line 1 `# askdb <버전> 릴리즈 노트`; the first line after it that is not blank is
  `<버전> · <YYYY-MM-DD> · <한 줄 요약>` with the same version (and the file name's version);
- the `##` sections are exactly SECTIONS, in that order; `###` only under `## 변경 내용`;
- each section has the table with the columns in TABLES; every table has a header row, a separator
  row and the same number of cells in every row; 구분 is one of KINDS;
- `## 업그레이드 방법` has exactly three numbered lines 1. 2. 3. and nothing else;
- `## 내려받기` holds the `{{ASSET_TABLE}}` line or an already filled `OS | 파일 | 크기` table;
- forbidden anywhere (code spans and comments included): the word 회사, secret-looking values,
  internal addresses (RFC 1918 IPs, *.local/.corp/.internal/.lan/.intranet/.intra hosts, intranet
  hosts). Loopback (localhost, 127.0.0.1) is allowed: it names this PC, not a network.
  In --template mode HTML comments (the rule text) are exempt and placeholders are accepted.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SECTIONS = ["한눈에 보기", "변경 내용", "확인하지 못한 것", "알려진 제한", "업그레이드 방법", "내려받기"]
TABLES = {
    "한눈에 보기": ["구분", "항목", "설명", "사용자가 할 일"],
    "변경 내용": ["영역", "변경", "효과"],
    "확인하지 못한 것": ["항목", "이유", "확인 방법"],
    "알려진 제한": ["항목", "설명"],
}
ASSET_COLUMNS = ["OS", "파일", "크기"]
KINDS = ["새 기능", "개선", "수정", "보안", "주의"]
MARKER = "{{ASSET_TABLE}}"
FORBIDDEN_WORDS = ["회사"]

VERSION = r"\d+\.\d+\.\d+(?:\.\d+)?"  # 0.8.10.1: a patch of a release
HEADER_RE = re.compile(rf"^# askdb ({VERSION}) 릴리즈 노트$")
META_RE = re.compile(rf"^({VERSION}) · (\d{{4}}-\d{{2}}-\d{{2}}) · (\S.*)$")
T_HEADER_RE = re.compile(r"^# askdb (<버전>|\d+\.\d+\.\d+(?:\.\d+)?) 릴리즈 노트$")
T_META_RE = re.compile(r"^(<버전>|\d+\.\d+\.\d+(?:\.\d+)?) · (<날짜>|\d{4}-\d{2}-\d{2}) · (\S.*)$")
SEP_CELL_RE = re.compile(r"^:?-{3,}:?$")
NUMBERED_RE = re.compile(r"^(\d+)\.\s+\S")
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)

SECRETS = [
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"), "API 키처럼 보이는 값(sk-...)"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"), "GitHub 토큰처럼 보이는 값"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "AWS 액세스 키처럼 보이는 값"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "개인 키 블록"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), "Slack 토큰처럼 보이는 값"),
    (re.compile(r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|token)\s*[=:]\s*['\"]?[^\s'\"`<>]{4,}"),
     "비밀값 대입(password=... 등)"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*"), "Bearer 토큰"),
]
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
INTERNAL = [
    (re.compile(rf"(?<![\d.])(?:10\.{_OCTET}|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.{_OCTET}\.{_OCTET}(?![\d.])"),
     "내부(RFC 1918) IP 주소"),
    (re.compile(r"(?i)\b[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)*\.(?:local|corp|internal|lan|intranet|intra)\b(?![.-]?\w)"),
     "내부 호스트 이름(.local/.corp/.internal/.lan/.intranet/.intra)"),
    (re.compile(r"(?i)\b(?:https?://)?(?:[a-z0-9-]+\.)*[a-z0-9-]*intranet[a-z0-9-]*(?:\.[a-z0-9-]+)+"),
     "인트라넷 호스트 이름"),
]


@dataclass
class Problem:
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


def strip_comments(text: str) -> str:
    """Drop HTML comments but keep their newlines, so line numbers stay the same."""
    return COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", body)]


def tables_in(lines: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    """Blocks of consecutive lines that start with `|`."""
    out: list[list[tuple[int, str]]] = []
    cur: list[tuple[int, str]] = []
    for no, line in lines:
        if line.lstrip().startswith("|"):
            cur.append((no, line))
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def check_table(path: str, block: list[tuple[int, str]], want: list[str] | None, probs: list[Problem],
                template: bool) -> list[list[str]]:
    """Well-formed table with the wanted header; returns the body rows."""
    first_no = block[0][0]
    header = split_row(block[0][1])
    if want is not None and header != want:
        probs.append(Problem(path, first_no, f"표 머리글이 '{' | '.join(header)}' 입니다. "
                                             f"'{' | '.join(want)}' 이어야 합니다"))
    if len(block) < 2:
        probs.append(Problem(path, first_no, "표에 구분선 행(|---|)이 없습니다"))
        return []
    sep_no, sep_line = block[1]
    sep = split_row(sep_line)
    if not all(SEP_CELL_RE.match(c) for c in sep):
        probs.append(Problem(path, sep_no, "표의 두 번째 행이 구분선(|---|---|)이 아닙니다"))
    if len(sep) != len(header):
        probs.append(Problem(path, sep_no, f"구분선 칸 수 {len(sep)}개가 머리글 칸 수 {len(header)}개와 다릅니다"))
    rows = []
    for no, line in block[2:]:
        cells = split_row(line)
        if len(cells) != len(header):
            probs.append(Problem(path, no, f"표 행의 칸 수 {len(cells)}개가 머리글 칸 수 {len(header)}개와 다릅니다"))
        if any(c == "" for c in cells):
            probs.append(Problem(path, no, "표에 빈 칸이 있습니다(없으면 '없음'이라고 쓰세요)"))
        rows.append(cells)
    if not rows and not template:
        probs.append(Problem(path, first_no, "표에 내용 행이 없습니다"))
    return rows


def check_text(text: str, path: str = "<text>", template: bool = False) -> list[Problem]:
    probs: list[Problem] = []
    raw_lines = text.splitlines()
    content = strip_comments(text) if template else text
    lines = content.splitlines()
    numbered = list(enumerate(lines, 1))

    # forbidden words, secrets, internal addresses: every line, code spans included
    for no, line in numbered:
        for word in FORBIDDEN_WORDS:
            if word in line:
                probs.append(Problem(path, no, f"'{word}'라는 낱말은 쓰지 않습니다('업무 PC'나 '조직'으로 쓰세요)"))
        for rx, what in SECRETS:
            if rx.search(line):
                probs.append(Problem(path, no, f"비밀값을 쓰면 안 됩니다: {what}"))
        for rx, what in INTERNAL:
            m = rx.search(line)
            if m:
                probs.append(Problem(path, no, f"내부 주소를 쓰면 안 됩니다: {what} '{m.group(0)}'"))

    # header and meta line
    header_re, meta_re = (T_HEADER_RE, T_META_RE) if template else (HEADER_RE, META_RE)
    if not raw_lines or not header_re.match(lines[0] if lines else ""):
        probs.append(Problem(path, 1, "첫 줄은 '# askdb <버전> 릴리즈 노트' 이어야 합니다(예: # askdb 0.8.4 릴리즈 노트)"))
        version = None
    else:
        version = header_re.match(lines[0]).group(1)
    meta_no, meta = next(((no, l) for no, l in numbered[1:] if l.strip()), (2, ""))
    m = meta_re.match(meta)
    if not m:
        probs.append(Problem(path, meta_no, "제목 다음 줄은 '<버전> · <YYYY-MM-DD> · <한 줄 요약>' 이어야 합니다"))
    elif version and m.group(1) != version:
        probs.append(Problem(path, meta_no, f"버전 {m.group(1)}이 제목의 버전 {version}과 다릅니다"))
    fm = re.match(rf"release-notes-({VERSION})\.md$", Path(path).name)
    if fm and version and fm.group(1) != version:
        probs.append(Problem(path, 1, f"파일 이름의 버전 {fm.group(1)}과 제목의 버전 {version}이 다릅니다"))

    # sections
    sections: list[tuple[str, int]] = []
    in_fence = False
    for no, line in numbered:
        if line.startswith("```"):
            in_fence = not in_fence
        if not in_fence and re.match(r"^##\s", line):
            sections.append((line[3:].strip(), no))
    names = [s for s, _ in sections]
    for name, no in sections:
        if name not in SECTIONS:
            probs.append(Problem(path, no, f"정해지지 않은 절 '## {name}' 입니다. 쓸 수 있는 절: {', '.join(SECTIONS)}"))
        elif names.count(name) > 1:
            probs.append(Problem(path, no, f"'## {name}' 절이 두 번 나옵니다"))
    for name in SECTIONS:
        if name not in names:
            probs.append(Problem(path, max(len(lines), 1), f"'## {name}' 절이 없습니다"))
    known = [s for s in names if s in SECTIONS]
    if known != [s for s in SECTIONS if s in known]:
        no = next(no for s, no in sections if s in SECTIONS)
        probs.append(Problem(path, no, f"절의 순서가 다릅니다. 순서: {' → '.join(SECTIONS)}"))

    bounds = {}
    for i, (name, no) in enumerate(sections):
        end = sections[i + 1][1] - 1 if i + 1 < len(sections) else len(lines)
        bounds.setdefault(name, (no, end))

    def body(name: str) -> list[tuple[int, str]]:
        start, end = bounds[name]
        return numbered[start:end]

    for name, no in sections:
        if name in SECTIONS and name != "변경 내용":
            start, end = bounds[name]
            for sno, sline in numbered[start:end]:
                if sline.startswith("### "):
                    probs.append(Problem(path, sno, f"'###' 소제목은 '## 변경 내용' 안에서만 씁니다"))

    # tables per section
    for name in ("한눈에 보기", "확인하지 못한 것", "알려진 제한"):
        if name not in bounds:
            continue
        blocks = tables_in(body(name))
        if not blocks:
            probs.append(Problem(path, bounds[name][0], f"'## {name}' 절에 표가 없습니다"))
        for block in blocks:
            rows = check_table(path, block, TABLES[name], probs, template)
            if name == "한눈에 보기":
                for (no, _), cells in zip(block[2:], rows):
                    if cells and cells[0] not in KINDS:
                        probs.append(Problem(path, no, f"구분 '{cells[0]}'은 쓸 수 없습니다. 쓸 수 있는 값: {', '.join(KINDS)}"))
    if "변경 내용" in bounds:
        sec = body("변경 내용")
        subs = [(no, l[4:].strip()) for no, l in sec if l.startswith("### ")]
        if not subs:
            probs.append(Problem(path, bounds["변경 내용"][0], "'## 변경 내용'에 '### <영역>' 소제목이 없습니다"))
        head = [(no, l) for no, l in sec if not subs or no < subs[0][0]]
        for block in tables_in(head):
            probs.append(Problem(path, block[0][0], "'## 변경 내용'의 표는 '### <영역>' 소제목 아래에 둡니다"))
        for i, (sno, title) in enumerate(subs):
            if not title:
                probs.append(Problem(path, sno, "'###' 소제목에 영역 이름이 없습니다"))
            end = subs[i + 1][0] if i + 1 < len(subs) else bounds["변경 내용"][1] + 1
            blocks = tables_in([(no, l) for no, l in sec if sno < no < end])
            if not blocks:
                probs.append(Problem(path, sno, f"'### {title}' 아래에 표가 없습니다"))
            for block in blocks:
                check_table(path, block, TABLES["변경 내용"], probs, template)

    if "업그레이드 방법" in bounds:
        sec = [(no, l) for no, l in body("업그레이드 방법") if l.strip()]
        nums = [(no, NUMBERED_RE.match(l)) for no, l in sec]
        for no, mm in nums:
            if not mm:
                probs.append(Problem(path, no, "'## 업그레이드 방법'에는 번호 줄(1. 2. 3.)만 씁니다"))
        got = [int(mm.group(1)) for _, mm in nums if mm]
        if got != [1, 2, 3]:
            probs.append(Problem(path, bounds["업그레이드 방법"][0],
                                 f"'## 업그레이드 방법'은 번호 줄 1. 2. 3. 세 줄이어야 합니다(지금: {got or '없음'})"))

    if "내려받기" in bounds:
        sec = body("내려받기")
        marker = [no for no, l in sec if l.strip() == MARKER]
        blocks = tables_in(sec)
        if len(marker) > 1:
            probs.append(Problem(path, marker[1], f"'{MARKER}' 줄은 한 번만 씁니다"))
        if marker and blocks:
            probs.append(Problem(path, blocks[0][0][0], f"'{MARKER}'와 채운 표가 함께 있습니다"))
        if not marker and not blocks:
            probs.append(Problem(path, bounds["내려받기"][0],
                                 f"'## 내려받기'에 '{MARKER}' 줄(또는 채운 'OS | 파일 | 크기' 표)이 없습니다"))
        for block in blocks:
            check_table(path, block, ASSET_COLUMNS, probs, template)
        for no, l in sec:
            if MARKER in l and l.strip() != MARKER:
                probs.append(Problem(path, no, f"'{MARKER}'는 그 줄에 혼자 있어야 합니다"))

    probs.sort(key=lambda p: p.line)
    return probs


# --- assets ---------------------------------------------------------------------------------------

OS_ORDER = ["Windows", "macOS", "Linux", "기타"]


def os_of(name: str) -> str:
    n = name.lower()
    if re.search(r"windows|win(32|64)|\.exe$|\.msi$", n):
        return "Windows"
    if re.search(r"macos|darwin|osx|\.dmg$|\.pkg$|-mac[-_.]", n):
        return "macOS"
    if re.search(r"linux|\.deb$|\.rpm$|\.appimage$", n):
        return "Linux"
    return "기타"


def human_size(size: int) -> str:
    """MB = 1024 × 1024 bytes (what GitHub's release page shows), one decimal."""
    return f"{size / (1024 * 1024):.1f} MB"


def load_assets(source: str) -> list[dict]:
    raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"자산 JSON을 읽지 못했습니다: {e}") from None
    assets = data.get("assets") if isinstance(data, dict) else data
    if not isinstance(assets, list) or not assets:
        raise ValueError("자산 JSON에 'assets' 목록이 없거나 비어 있습니다(gh release view <tag> --json assets)")
    for a in assets:
        if not isinstance(a, dict) or not isinstance(a.get("name"), str) or not isinstance(a.get("size"), int):
            raise ValueError(f"자산 항목에 name(문자열)과 size(정수)가 있어야 합니다: {a!r}")
    return assets


def asset_table(assets: list[dict]) -> str:
    rows = sorted(assets, key=lambda a: (OS_ORDER.index(os_of(a["name"])), a["name"]))
    out = ["| " + " | ".join(ASSET_COLUMNS) + " |", "|---|---|---|"]
    for a in rows:
        name = a["name"].replace("|", "\\|")
        url = a.get("url") or ""
        cell = f"[`{name}`]({url})" if url.startswith("https://") else f"`{name}`"
        out.append(f"| {os_of(a['name'])} | {cell} | {human_size(a['size'])} |")
    return "\n".join(out)


def fill_assets(text: str, assets: list[dict]) -> str:
    lines = text.split("\n")
    idx = [i for i, l in enumerate(lines) if l.strip() == MARKER]
    if len(idx) != 1:
        raise ValueError(f"'{MARKER}' 줄이 정확히 한 번 있어야 합니다(찾은 수: {len(idx)})")
    lines[idx[0]] = asset_table(assets)
    return "\n".join(lines)


def render(text: str, assets: list[dict] | None) -> str:
    out = strip_comments(text)
    if assets is not None:
        out = fill_assets(out, assets)
    elif any(l.strip() == MARKER for l in out.splitlines()):
        raise ValueError(f"'{MARKER}'가 남아 있습니다. --assets 로 자산 JSON을 주세요")
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip() + "\n"
    return out


# --- cli ------------------------------------------------------------------------------------------

def utf8_streams() -> None:
    """Korean in and out on any console: a Windows one is cp1252/cp949 by default."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):  # a stream already in use or not text: left as it is
                pass


def main(argv: list[str] | None = None) -> int:
    utf8_streams()
    ap = argparse.ArgumentParser(prog="release_notes.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="릴리즈 노트를 템플릿 규칙으로 검사")
    c.add_argument("files", nargs="+")
    c.add_argument("--template", action="store_true", help="템플릿 파일 검사(자리표시자 허용, 주석 제외)")
    f = sub.add_parser("fill-assets", help="{{ASSET_TABLE}}를 내려받기 표로 바꿈")
    f.add_argument("notes")
    f.add_argument("--assets", required=True, help="gh release view <tag> --json assets 결과 파일 또는 -")
    f.add_argument("--out")
    r = sub.add_parser("render", help="gh release edit --notes-file 에 줄 최종 마크다운")
    r.add_argument("notes")
    r.add_argument("--assets")
    r.add_argument("--out")
    args = ap.parse_args(argv)

    if args.cmd == "check":
        bad = 0
        for name in args.files:
            p = Path(name)
            template = args.template or p.name == "release-notes-TEMPLATE.md"
            probs = check_text(p.read_text(encoding="utf-8"), name, template=template)
            for pr in probs:
                print(pr, file=sys.stderr)
            bad += bool(probs)
            if not probs:
                print(f"{name}: ok")
        return 1 if bad else 0

    text = Path(args.notes).read_text(encoding="utf-8")
    try:
        probs = check_text(text, args.notes)
        if probs:
            for pr in probs:
                print(pr, file=sys.stderr)
            return 1
        assets = load_assets(args.assets) if args.assets else None
        if args.cmd == "fill-assets":
            out = fill_assets(text, assets)
        else:
            out = render(text, assets)
            probs = check_text(out, args.notes)
            if probs:
                for pr in probs:
                    print(pr, file=sys.stderr)
                return 1
    except ValueError as e:
        print(f"{args.notes}: {e}", file=sys.stderr)
        return 1
    if args.out:
        Path(args.out).write_text(out, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
