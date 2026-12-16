"""scripts/release_notes.py: the release-notes checker, the download table and the rendered text."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "release_notes.py"
_spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
rn = importlib.util.module_from_spec(_spec)
sys.modules["release_notes"] = rn  # dataclasses look the module up by name
_spec.loader.exec_module(rn)

VALID = """# askdb 1.2.3 릴리즈 노트

1.2.3 · 2026-12-16 · 시험용 노트

## 한눈에 보기

| 구분 | 항목 | 설명 | 사용자가 할 일 |
|---|---|---|---|
| 새 기능 | 무언가 | 된다 | 없음 |
| 주의 | 다른 것 | `http://localhost:8780` 은 이 PC입니다 | 없음 |

## 변경 내용

### 동기화

| 영역 | 변경 | 효과 |
|---|---|---|
| 진행 | 1초마다 알림 | 덜 답답함 |

- 표에 다 넣지 못한 사실은 이렇게 표 아래 목록으로 둘 수 있습니다.

## 확인하지 못한 것

| 항목 | 이유 | 확인 방법 |
|---|---|---|
| 업무 PC | 실행해 보지 않음 | 업무 PC에서 실행 |

## 알려진 제한

| 항목 | 설명 |
|---|---|
| 한도 | 60초 |

## 업그레이드 방법

1. 저장 폴더를 복사합니다.
2. 올립니다.
3. `지금 동기화`를 누릅니다.

## 내려받기

{{ASSET_TABLE}}
"""

ASSETS = {"assets": [
    {"name": "askdb-1.2.3-linux-x86_64.tar.gz", "size": 150_000_000, "url": "https://github.com/o/r/releases/download/v1.2.3/askdb-1.2.3-linux-x86_64.tar.gz"},
    {"name": "askdb-1.2.3-windows-x64.zip", "size": 230_686_720, "url": "https://github.com/o/r/releases/download/v1.2.3/askdb-1.2.3-windows-x64.zip"},
    {"name": "askdb-1.2.3-macos-arm64.zip", "size": 419_430_400, "contentType": "application/zip"},
    {"name": "SHA256SUMS", "size": 512},
]}


def problems(text, path="release-notes-1.2.3.md", template=False):
    return [str(p) for p in rn.check_text(text, path, template=template)]


def one(text, needle, **kw):
    got = problems(text, **kw)
    assert got, "expected a problem"
    assert any(needle in p for p in got), got
    return got


def test_valid_notes_pass():
    assert problems(VALID) == []


@pytest.mark.parametrize("old,new,needle", [
    ("# askdb 1.2.3 릴리즈 노트", "# askdb 1.2.3", "첫 줄은"),
    ("1.2.3 · 2026-12-16 · 시험용 노트", "1.2.3 - 2026-12-16 - 시험용", "제목 다음 줄은"),
    ("1.2.3 · 2026-12-16 · 시험용 노트", "1.2.4 · 2026-12-16 · 시험용", "제목의 버전"),
    ("1.2.3 · 2026-12-16 · 시험용 노트", "1.2.3 · 2026/12/16 · 시험용", "제목 다음 줄은"),
    ("## 알려진 제한", "## 알려진 한계", "정해지지 않은 절"),
    ("| 새 기능 | 무언가", "| 기능 | 무언가", "구분 '기능'은 쓸 수 없습니다"),
    ("| 한도 | 60초 |", "| 한도 | 60초 | 더 |", "칸 수 3개가 머리글 칸 수 2개"),
    ("| 항목 | 설명 |\n|---|---|", "| 항목 | 설명 |\n| 한도 | 60초 |", "구분선"),
    ("| 항목 | 이유 | 확인 방법 |", "| 항목 | 이유 | 방법 |", "표 머리글이"),
    ("| 진행 | 1초마다 알림 | 덜 답답함 |", "| 진행 | 1초마다 알림 |  |", "빈 칸"),
    ("3. `지금 동기화`를 누릅니다.\n", "", "세 줄이어야"),
    ("3. `지금 동기화`를 누릅니다.", "3. 누릅니다.\n4. 또.", "세 줄이어야"),
    ("1. 저장 폴더를 복사합니다.", "- 저장 폴더를 복사합니다.", "번호 줄(1. 2. 3.)만"),
    ("{{ASSET_TABLE}}", "", "{{ASSET_TABLE}}"),
    ("{{ASSET_TABLE}}", "파일: {{ASSET_TABLE}}", "혼자 있어야"),
    ("### 동기화\n", "", "'### <영역>' 소제목이 없습니다"),
    ("## 알려진 제한\n", "## 알려진 제한\n\n### 하위\n", "'## 변경 내용' 안에서만"),
    ("업무 PC에서 실행 |", "회사 PC에서 실행 |", "'회사'"),
    ("| 한도 | 60초 |", "| 한도 | 키 sk-ant-abcdefghijklmnopqrstuvwx |", "sk-"),
    ("| 한도 | 60초 |", "| 한도 | ghp_abcdefghijklmnopqrstuvwxyz0123 |", "GitHub 토큰"),
    ("| 한도 | 60초 |", "| 한도 | AKIAABCDEFGHIJKLMNOP |", "AWS"),
    ("| 한도 | 60초 |", "| 한도 | -----BEGIN RSA PRIVATE KEY----- |", "개인 키"),
    ("| 한도 | 60초 |", "| 한도 | `password=hunter22` |", "비밀값 대입"),
    ("| 한도 | 60초 |", "| 한도 | Authorization: Bearer abcdefghijklmnop1234 |", "Bearer"),
    ("| 한도 | 60초 |", "| 한도 | `http://10.1.2.3:8080` |", "RFC 1918"),
    ("| 한도 | 60초 |", "| 한도 | 172.20.0.5 |", "RFC 1918"),
    ("| 한도 | 60초 |", "| 한도 | 192.168.0.10 |", "RFC 1918"),
    ("| 한도 | 60초 |", "| 한도 | build.corp |", "내부 호스트"),
    ("| 한도 | 60초 |", "| 한도 | wiki.internal |", "내부 호스트"),
    ("| 한도 | 60초 |", "| 한도 | printer.local |", "내부 호스트"),
    ("| 한도 | 60초 |", "| 한도 | intranet.example.com |", "인트라넷"),
])
def test_each_rule_fails_with_a_clear_message(old, new, needle):
    assert old in VALID
    one(VALID.replace(old, new, 1), needle)


def test_section_order_and_missing_section():
    a, b = "## 확인하지 못한 것", "## 알려진 제한"
    swapped = VALID.replace(a, "@@A").replace(b, a).replace("@@A", b)
    one(swapped, "순서")
    one(VALID.replace("## 알려진 제한\n\n| 항목 | 설명 |\n|---|---|\n| 한도 | 60초 |\n", ""), "'## 알려진 제한' 절이 없습니다")


def test_problems_carry_file_and_line():
    bad = VALID.replace("| 새 기능 | 무언가", "| 기능 | 무언가")
    got = problems(bad, "docs/release-notes-1.2.3.md")
    line = bad.splitlines().index("| 기능 | 무언가 | 된다 | 없음 |") + 1
    assert f"docs/release-notes-1.2.3.md:{line}: 구분 '기능'" in got[0]


def test_file_name_version_must_match():
    one(VALID, "파일 이름의 버전", path="release-notes-9.9.9.md")


def test_loopback_and_other_ranges_are_allowed():
    text = VALID.replace("| 한도 | 60초 |", "| 한도 | 127.0.0.1, 172.x, 172.16~31, 169.254, 100.64.0.0/10, 0.0.0.0, 172.32.0.1 |")
    assert problems(text) == []


def test_forbidden_word_in_a_comment_counts_outside_template_mode():
    text = VALID.replace("## 한눈에 보기", "<!-- 회사 -->\n## 한눈에 보기")
    one(text, "'회사'")
    tmpl = text.replace("1.2.3", "<버전>").replace("2026-12-16", "<날짜>")
    assert problems(tmpl, "release-notes-TEMPLATE.md", template=True) == []


def test_filled_asset_table_passes_and_bad_one_fails():
    filled = rn.fill_assets(VALID, ASSETS["assets"])
    assert problems(filled) == []
    one(filled.replace("| OS | 파일 | 크기 |", "| OS | 이름 | 크기 |"), "표 머리글이")
    one(filled + "\n{{ASSET_TABLE}}\n", "함께 있습니다")


def test_fill_assets_maps_os_and_sizes():
    table = rn.asset_table(ASSETS["assets"])
    lines = table.splitlines()
    assert lines[0] == "| OS | 파일 | 크기 |"
    assert lines[1] == "|---|---|---|"
    assert lines[2] == ("| Windows | [`askdb-1.2.3-windows-x64.zip`](https://github.com/o/r/releases/download/"
                        "v1.2.3/askdb-1.2.3-windows-x64.zip) | 220.0 MB |")
    assert lines[3] == "| macOS | `askdb-1.2.3-macos-arm64.zip` | 400.0 MB |"
    assert lines[4].startswith("| Linux | [`askdb-1.2.3-linux-x86_64.tar.gz`]") and lines[4].endswith("| 143.1 MB |")
    assert lines[5] == "| 기타 | `SHA256SUMS` | 0.0 MB |"


@pytest.mark.parametrize("name,os_", [
    ("askdb-0.8.4-windows-x64.zip", "Windows"), ("setup.exe", "Windows"),
    ("askdb-0.8.4-macos-arm64.zip", "macOS"), ("askdb-darwin.tar.gz", "macOS"),
    ("askdb-0.8.4-linux-x86_64.zip", "Linux"), ("askdb-0.8.4-linux-x86_64.tar.gz", "Linux"),
    ("notes.txt", "기타"),
])
def test_os_of(name, os_):
    assert rn.os_of(name) == os_


def run(*args, stdin=None):
    # The console of a Windows runner (cp1252): the script must still print Korean, in UTF-8.
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True,
                          text=True, encoding="utf-8", env=env)


def test_cli_fill_assets_from_file_and_stdin(tmp_path):
    notes = tmp_path / "release-notes-1.2.3.md"
    notes.write_text(VALID, encoding="utf-8")
    assets = tmp_path / "assets.json"
    assets.write_text(json.dumps(ASSETS), encoding="utf-8")
    r = run("fill-assets", str(notes), "--assets", str(assets))
    assert r.returncode == 0, r.stderr
    assert "{{ASSET_TABLE}}" not in r.stdout and "| Windows |" in r.stdout
    out = tmp_path / "filled.md"
    r = run("fill-assets", str(notes), "--assets", "-", "--out", str(out), stdin=json.dumps(ASSETS))
    assert r.returncode == 0, r.stderr
    assert "| macOS | `askdb-1.2.3-macos-arm64.zip` | 400.0 MB |" in out.read_text(encoding="utf-8")


def test_cli_fill_assets_rejects_bad_json(tmp_path):
    notes = tmp_path / "release-notes-1.2.3.md"
    notes.write_text(VALID, encoding="utf-8")
    for bad in ("not json", '{"assets": []}', '{"assets": [{"name": "x"}]}'):
        r = run("fill-assets", str(notes), "--assets", "-", stdin=bad)
        assert r.returncode == 1 and r.stderr.strip()


def test_cli_render_strips_comments_and_fills(tmp_path):
    notes = tmp_path / "release-notes-1.2.3.md"
    notes.write_text(VALID.replace("## 한눈에 보기", "<!-- 작성 메모:\n여러 줄 -->\n\n\n## 한눈에 보기"),
                     encoding="utf-8")
    assets = tmp_path / "assets.json"
    assets.write_text(json.dumps(ASSETS), encoding="utf-8")
    r = run("render", str(notes), "--assets", str(assets))
    assert r.returncode == 0, r.stderr
    assert "<!--" not in r.stdout and "작성 메모" not in r.stdout
    assert "\n\n\n" not in r.stdout
    assert r.stdout.startswith("# askdb 1.2.3 릴리즈 노트\n")
    assert "| Windows | [`askdb-1.2.3-windows-x64.zip`]" in r.stdout
    assert r.stdout.endswith("| 기타 | `SHA256SUMS` | 0.0 MB |\n")
    assert rn.check_text(r.stdout, str(notes)) == []


def test_cli_render_without_assets_needs_them(tmp_path):
    notes = tmp_path / "release-notes-1.2.3.md"
    notes.write_text(VALID, encoding="utf-8")
    r = run("render", str(notes))
    assert r.returncode == 1 and "--assets" in r.stderr
    filled = tmp_path / "release-notes-1.2.4.md"
    filled.write_text(rn.fill_assets(VALID, ASSETS["assets"]).replace("1.2.3", "1.2.4"), encoding="utf-8")
    r = run("render", str(filled))
    assert r.returncode == 0, r.stderr


def test_cli_check_reports_file_line_and_exits_nonzero(tmp_path):
    good = tmp_path / "release-notes-1.2.3.md"
    good.write_text(VALID, encoding="utf-8")
    bad = tmp_path / "release-notes-1.2.4.md"
    bad.write_text(VALID.replace("1.2.3", "1.2.4").replace("업무 PC에서 실행", "회사 PC에서 실행"), encoding="utf-8")
    r = run("check", str(good))
    assert r.returncode == 0 and "ok" in r.stdout
    r = run("check", str(good), str(bad))
    assert r.returncode == 1
    assert f"{bad}:" in r.stderr and "'회사'" in r.stderr


def test_template_passes_in_template_mode():
    tmpl = ROOT / "docs" / "release-notes-TEMPLATE.md"
    assert problems(tmpl.read_text(encoding="utf-8"), str(tmpl), template=True) == []
    r = run("check", str(tmpl))  # the template's name turns template mode on
    assert r.returncode == 0, r.stderr


# Notes kept as they were released, in the format of their time (0.8.2 and 0.8.3 are not to be rewritten; 0.8.4-0.8.8
# went out in the older table form): not held to the template.
AS_RELEASED = {f"release-notes-0.8.{n}.md" for n in range(2, 9)}
NOTES = sorted(p for p in (ROOT / "docs").glob("release-notes-*.md")
               if p.name != "release-notes-TEMPLATE.md" and p.name not in AS_RELEASED and p.name[14:15].isdigit())


@pytest.mark.parametrize("path", NOTES, ids=[p.name for p in NOTES])
def test_every_release_notes_file_passes(path):
    assert problems(path.read_text(encoding="utf-8"), str(path)) == []
