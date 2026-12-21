"""Checks of the user-facing documentation: README.md, docs/guide/, docs/wiki/ and the doc rules files.

The rules are written down in docs/STYLE.md. Nothing here calls a model or the network.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import urllib.parse
from functools import lru_cache
from pathlib import Path

import pytest

import askdb

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
GUIDE = ROOT / "docs" / "guide"
WIKI = ROOT / "docs" / "wiki"
STATIC = ROOT / "askdb" / "static"
EXTRA = [ROOT / "docs" / n for n in ("STYLE.md", "images-todo.md", "README-next.md", "RELEASING.md")] + [ROOT / "CHANGELOG.md"]
CHECKLIST = ROOT / "tests" / "data" / "readme-0.8.4-checklist.txt"

REPO_BLOB = "https://github.com/doogeol/askdb-analyst/blob/main/"
REPO_TREE = "https://github.com/doogeol/askdb-analyst/tree/main/"
REPO_RAW = "https://raw.githubusercontent.com/doogeol/askdb-analyst/main/"
WIKI_URL = "https://github.com/doogeol/askdb-analyst/wiki"

BANNED_TERMS = ["회사", "사내", "창고", "백엔드", "단어 검색", "임베딩 검색", "벡터 검색"]
BRANDS = ["Claude", "Anthropic", "OpenAI", "Codex", "ChatGPT", "GPT", "Gemini", "Copilot"]
BRAND_PAGES = {"AI-연결.md", "보안과-개인정보.md"}
MERMAID_KINDS = ("flowchart", "graph", "sequenceDiagram", "stateDiagram", "stateDiagram-v2", "classDiagram", "erDiagram")
NO_TEMPLATE = {"_Sidebar.md", "_Footer.md", "PUBLISH.md"}


def guide_pages() -> list[Path]:
    return sorted(GUIDE.glob("*.md"))


def wiki_pages() -> list[Path]:
    return sorted(WIKI.glob("*.md"))


def user_docs() -> list[Path]:
    return [README, *guide_pages(), *wiki_pages()]


def all_docs() -> list[Path]:
    return [*user_docs(), *[p for p in EXTRA if p.exists()]]


def rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


# ---------- markdown helpers ----------

FENCE = re.compile(r"^\s*(```+|~~~+)(.*)$")


def split_code(text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str, list[str]]]]:
    """Return (prose lines with numbers, code blocks as (start line, info, lines))."""
    prose: list[tuple[int, str]] = []
    blocks: list[tuple[int, str, list[str]]] = []
    fence = None
    for n, line in enumerate(text.splitlines(), 1):
        m = FENCE.match(line)
        if fence is None and m:
            fence = (m.group(1), n, m.group(2).strip(), [])
            continue
        if fence is not None:
            if m and m.group(1).startswith(fence[0][0]) and len(m.group(1)) >= len(fence[0]) and not m.group(2).strip():
                blocks.append((fence[1], fence[2], fence[3]))
                fence = None
            else:
                fence[3].append(line)
            continue
        prose.append((n, line))
    assert fence is None, f"unclosed code fence opened at line {fence[1]}"
    return prose, blocks


def strip_code_spans(line: str) -> str:
    return re.sub(r"(`+)(?:(?!\1).)+?\1", "", line)


def prose_text(path: Path) -> list[tuple[int, str]]:
    prose, _ = split_code(path.read_text(encoding="utf-8"))
    # drop HTML comments
    out, in_comment = [], False
    for n, line in prose:
        if in_comment:
            if "-->" in line:
                in_comment = False
                line = line.split("-->", 1)[1]
            else:
                continue
        line = re.sub(r"<!--.*?-->", "", line)
        if "<!--" in line:
            line, in_comment = line.split("<!--", 1)[0], True
        out.append((n, line))
    return out


LINK = re.compile(r"(!?)\[((?:[^\[\]]|\[[^\]]*\])*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
IMG_TAG = re.compile(r"<img\b[^>]*>", re.I)


def links(path: Path):
    for n, line in prose_text(path):
        bare = strip_code_spans(line)
        for m in LINK.finditer(bare):
            yield n, bool(m.group(1)), m.group(2), m.group(3)
        for m in IMG_TAG.finditer(bare):
            src = re.search(r'src="([^"]+)"', m.group(0))
            alt = re.search(r'alt="([^"]*)"', m.group(0))
            yield n, True, alt.group(1) if alt else "", src.group(1) if src else ""


def resolve(path: Path, target: str) -> Path | None:
    """The local file a link points at, or None when it is not ours to check (web, mail, anchors)."""
    target = target.strip()
    for prefix in (REPO_BLOB, REPO_TREE, REPO_RAW):
        if target.startswith(prefix):
            return ROOT / urllib.parse.unquote(target[len(prefix):].split("#")[0])
    if target.startswith(WIKI_URL):
        page = target[len(WIKI_URL):].strip("/").split("#")[0]
        return WIKI / ((urllib.parse.unquote(page) or "Home") + ".md")
    if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#"):
        return None
    clean = urllib.parse.unquote(target.split("#")[0].split("?")[0])
    if not clean:
        return None
    if path.parent == WIKI:
        if clean.endswith(".md"):
            return WIKI / ("__wiki links have no .md__" + clean)
        if "/" not in clean:
            return WIKI / (clean + ".md")
    return (path.parent / clean).resolve()


# ---------- links and images ----------

@pytest.mark.parametrize("path", all_docs(), ids=rel)
def test_relative_links_and_images_resolve(path: Path) -> None:
    bad = []
    for n, _img, _text, target in links(path):
        local = resolve(path, target)
        if local is not None and not local.exists():
            bad.append(f"{rel(path)}:{n}: {target}")
    assert not bad, "links that lead nowhere:\n" + "\n".join(bad)


@pytest.mark.parametrize("path", user_docs(), ids=rel)
def test_images_have_alt_text_and_exist(path: Path) -> None:
    bad = []
    for n, img, text, target in links(path):
        if not img:
            continue
        if not text.strip():
            bad.append(f"{rel(path)}:{n}: image without alt text: {target}")
        if target.startswith("https://img.shields.io/") or target.startswith("https://github.com/doogeol/askdb-analyst/actions/"):
            continue
        local = resolve(path, target)
        if local is None or not local.is_file():
            bad.append(f"{rel(path)}:{n}: image not in the repo: {target}")
    assert not bad, "\n".join(bad)


def test_wiki_links_use_page_names() -> None:
    bad = []
    for page in wiki_pages():
        for n, img, _t, target in links(page):
            if img:
                continue
            if not re.match(r"^[a-z]+:", target) and not target.startswith("#") and "/" in target.split("#")[0]:
                bad.append(f"{rel(page)}:{n}: {target} (a wiki cannot reach repo paths; use {REPO_BLOB}…)")
    assert not bad, "\n".join(bad)


# ---------- README shape ----------

def test_readme_is_short_and_renders_on_github() -> None:
    text = README.read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 300
    assert len(text.encode("utf-8")) < 500_000
    assert "<script" not in text.lower()
    assert re.search(r"^## English summary", text, re.M), "README keeps an English summary section"


def documented_versions() -> set[str]:
    found = {askdb.__version__}
    for p in (ROOT / "docs").glob("release-notes-*.md"):
        m = re.match(r"release-notes-(\d+\.\d+\.\d+(?:\.\d+)?)\.md$", p.name)
        if m:
            found.add(m.group(1))
    changelog = ROOT / "CHANGELOG.md"
    if changelog.exists():
        # every version the changelog names (headings, and the line about the early tags without notes)
        found |= set(re.findall(r"(?<![\d.])(0\.\d+\.\d+\.\d+|\d+\.\d+\.\d+)(?![\d.])", changelog.read_text(encoding="utf-8")))
    return found


def test_readme_versions_are_current_or_documented() -> None:
    known = documented_versions()
    text = README.read_text(encoding="utf-8")
    seen = set(re.findall(r"(?<![\d.])(0\.\d+\.\d+\.\d+|\d+\.\d+\.\d+)(?![\d.])", text))
    # versions of other programs written next to their names are not askdb versions
    seen = {v for v in seen if not re.search(rf"(OpenCode|Claude Code|Codex|Python|glibc|CLI)\s*{re.escape(v)}", text)}
    assert seen <= known, f"README names versions that are neither {askdb.__version__} nor documented: {sorted(seen - known)}"
    assert "https://img.shields.io/github/v/release/doogeol/askdb-analyst" in text
    assert "https://github.com/doogeol/askdb-analyst/releases/latest" in text
    assert "img.shields.io/badge/version-" not in text


# ---------- commands ----------

@lru_cache(maxsize=None)
def cli_help(*words: str) -> str:
    code = "import sys; from askdb.cli import main; main(sys.argv[1:])"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    res = subprocess.run([sys.executable, "-c", code, *words, "--help"], capture_output=True, text=True,
                         encoding="utf-8", cwd=ROOT, timeout=120, env=env)
    return res.stdout + res.stderr


def subcommands() -> set[str]:
    m = re.search(r"\{([a-z,\-]+)\}", cli_help())
    assert m, cli_help()
    return set(m.group(1).split(","))


def askdb_commands(path: Path) -> list[tuple[int, list[str]]]:
    out = []
    _, blocks = split_code(path.read_text(encoding="utf-8"))
    for start, info, lines in blocks:
        if info and info.split()[0] not in ("bash", "sh", "shell", "powershell", "ps1", "console", "text"):
            continue
        for i, line in enumerate(lines):
            line = line.split(" #")[0].strip()
            m = re.search(r"(?:^|[\s/\\])askdb(?:\.exe)?\s+([a-z][\w-]*)(.*)$", line)
            if m and not line.startswith(("pip", "python", "claude mcp", "ln ", "tar ", "scp ")):
                out.append((start + 1 + i, [m.group(1), *re.findall(r"(?<!\S)(--[a-z][\w-]*)", m.group(2))]))
    return out


@pytest.mark.parametrize("path", [README, GUIDE / "명령줄.md", WIKI / "명령줄-참고.md", WIKI / "시작하기.md", GUIDE / "시작하기.md"], ids=rel)
def test_commands_shown_exist_in_help(path: Path) -> None:
    if not path.exists():
        pytest.fail(f"{rel(path)} is missing")
    subs = subcommands()
    bad = []
    for n, (sub, *flags) in askdb_commands(path):
        if sub not in subs:
            bad.append(f"{rel(path)}:{n}: askdb {sub} is not a command")
            continue
        text = cli_help(sub)
        for flag in flags:
            if flag in ("--help",):
                continue
            nested = [cli_help(sub, w) for w in ("plan", "build", "set", "show", "move", "recover", "status", "stop", "ticket", "set-data", "attach")
                      if sub in ("wiki", "data", "remote")]
            if flag not in text and not any(flag in t for t in nested):
                bad.append(f"{rel(path)}:{n}: askdb {sub} has no {flag}")
    assert not bad, "\n".join(bad)


def test_quick_start_commands_exist() -> None:
    text = README.read_text(encoding="utf-8")
    m = re.search(r"^## 빠른 시작.*?(?=^## )", text, re.M | re.S)
    assert m, "README has a 빠른 시작 section"
    quick = m.group(0)
    subs = subcommands()
    used = re.findall(r"askdb(?:\.exe)?\s+([a-z][\w-]*)", quick)
    assert used, "the quick start shows at least one askdb command"
    assert set(used) <= subs, set(used) - subs


# ---------- information kept from the old README ----------

def test_old_readme_information_is_kept() -> None:
    """Every code span of the 0.8.4 README (the checklist) is still written in README.md or docs/guide/.

    Lines starting with 'DROPPED: ' were wrong in the old README and are left out on purpose.
    """
    corpus = "\n".join(p.read_text(encoding="utf-8") for p in [README, *guide_pages()])
    missing = []
    for line in CHECKLIST.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith(("#", "DROPPED: ")):
            continue
        if line not in corpus:
            missing.append(line)
    assert not missing, f"{len(missing)} items of the old README are no longer written anywhere:\n" + "\n".join(missing[:80])


# ---------- words ----------

@pytest.mark.parametrize("path", user_docs(), ids=rel)
def test_banned_terms(path: Path) -> None:
    bad = []
    for n, line in prose_text(path):
        bare = strip_code_spans(line)
        for term in BANNED_TERMS:
            if term in bare:
                bad.append(f"{rel(path)}:{n}: '{term}' (see docs/STYLE.md)")
    assert not bad, "\n".join(bad)


def readme_brand_lines() -> set[int]:
    """Line numbers of README's '## AI 연결' section, where vendor names are allowed."""
    allowed, inside = set(), False
    for n, line in enumerate(README.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("## "):
            inside = line.strip().startswith("## AI 연결")
        if inside:
            allowed.add(n)
    return allowed


@pytest.mark.parametrize("path", user_docs(), ids=rel)
def test_ai_brand_names_only_in_connection_sections(path: Path) -> None:
    if path.name in BRAND_PAGES:
        return
    allowed = readme_brand_lines() if path == README else set()
    bad = []
    for n, line in prose_text(path):
        if n in allowed:
            continue
        bare = strip_code_spans(re.sub(r"\]\([^)]*\)", "]", line))
        for brand in BRANDS:
            if re.search(rf"(?<![A-Za-z]){brand}(?![A-Za-z])", bare):
                bad.append(f"{rel(path)}:{n}: {brand}")
    assert not bad, "AI vendor names outside the connection sections:\n" + "\n".join(bad)


@lru_cache(maxsize=1)
def static_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(STATIC.glob("*")) if p.suffix in (".js", ".html"))


def bold_labels(path: Path):
    for n, line in prose_text(path):
        for m in re.finditer(r"(?<!\*)\*\*(?!\*)(.+?)(?<!\*)\*\*(?!\*)", strip_code_spans(line)):
            yield n, m.group(1)


@pytest.mark.parametrize("path", [*user_docs(), *[p for p in EXTRA if p.name in ("STYLE.md", "images-todo.md")]], ids=rel)
def test_bold_text_is_a_real_ui_label(path: Path) -> None:
    ui = static_text()
    bad = []
    for n, label in bold_labels(path):
        for part in re.split(r"\s*[›>]\s*", label):
            part = part.strip()
            if part and part not in ui:
                bad.append(f"{rel(path)}:{n}: **{label}** ('{part}' is not in askdb/static)")
    assert not bad, "bold is only for UI labels written exactly as in the app (docs/STYLE.md):\n" + "\n".join(bad)


# ---------- tables ----------

def cells(row: str) -> int:
    bare = strip_code_spans(row.replace("\\|", ""))
    bare = bare.strip()
    if bare.startswith("|"):
        bare = bare[1:]
    if bare.endswith("|"):
        bare = bare[:-1]
    return bare.count("|") + 1


@pytest.mark.parametrize("path", all_docs(), ids=rel)
def test_tables_are_well_formed(path: Path) -> None:
    bad = []
    rows: list[tuple[int, str]] = []

    def flush() -> None:
        if not rows:
            return
        if len(rows) < 2 or not re.match(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$", rows[1][1]):
            bad.append(f"{rel(path)}:{rows[0][0]}: table without a header separator row")
        else:
            width = cells(rows[0][1])
            for n, r in rows[1:]:
                if cells(r) != width:
                    bad.append(f"{rel(path)}:{n}: {cells(r)} cells, header has {width}")
        rows.clear()

    for n, line in prose_text(path):
        if line.lstrip().startswith("|"):
            rows.append((n, line))
        else:
            flush()
    flush()
    assert not bad, "\n".join(bad)


# ---------- mermaid ----------

@pytest.mark.parametrize("path", user_docs(), ids=rel)
def test_mermaid_blocks_look_valid(path: Path) -> None:
    _, blocks = split_code(path.read_text(encoding="utf-8"))
    bad = []
    lines = path.read_text(encoding="utf-8").splitlines()
    for start, info, body in blocks:
        if info != "mermaid":
            continue
        first = next((b.strip() for b in body if b.strip() and not b.strip().startswith("%%")), "")
        if not first.split() or first.split()[0] not in MERMAID_KINDS:
            bad.append(f"{rel(path)}:{start}: unknown diagram kind '{first}'")
        for i, b in enumerate(body):
            s = re.sub(r'"[^"]*"', "", b)
            for o, c in ("[]", "()", "{}"):
                if s.count(o) != s.count(c):
                    bad.append(f"{rel(path)}:{start + 1 + i}: unbalanced {o}{c}: {b.strip()}")
            if b.count('"') % 2:
                bad.append(f"{rel(path)}:{start + 1 + i}: odd number of quotes: {b.strip()}")
        # a one-line caption follows every diagram
        end = start + len(body) + 1
        after = next((l.strip() for l in lines[end:end + 3] if l.strip()), "")
        if not after.startswith("*그림"):
            bad.append(f"{rel(path)}:{start}: diagram without a '*그림: …*' caption")
    assert not bad, "\n".join(bad)


# ---------- page template, wiki structure ----------

@pytest.mark.parametrize("path", [p for p in [*guide_pages(), *wiki_pages()] if p.name not in NO_TEMPLATE], ids=rel)
def test_page_template(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert re.match(r"^# \S", text), "starts with a level-1 title"
    assert re.search(r"^> 요약: \S", text, re.M), "has a '> 요약:' box"
    m = re.search(r"^마지막 확인 버전: (\S+)", text, re.M)
    assert m and m.group(1) == askdb.__version__, "has 'last updated for version' equal to askdb.__version__"
    assert re.search(r"^## 다음 단계", text, re.M), "ends with '## 다음 단계' (no dead ends)"
    levels = [len(h) for h in re.findall(r"^(#+) ", "\n".join(l for _, l in prose_text(path)), re.M)]
    for a, b in zip(levels, levels[1:]):
        assert b <= a + 1, f"heading levels jump from {a} to {b}"


def test_wiki_has_the_required_pages_and_sidebar() -> None:
    names = {p.stem for p in wiki_pages()}
    for need in ("Home", "_Sidebar", "_Footer", "시작하기", "AI-연결", "문제-해결", "자주-묻는-질문", "용어집",
                 "릴리즈-노트", "개발자-안내", "보안과-개인정보", "알려진-제한과-미확인", "명령줄-참고", "설정-참고"):
        assert need in names, f"docs/wiki/{need}.md is missing"
    sidebar = (WIKI / "_Sidebar.md").read_text(encoding="utf-8")
    linked = {urllib.parse.unquote(t.split("#")[0]) for _, _, _, t in links(WIKI / "_Sidebar.md")}
    for page in names - {"_Sidebar", "_Footer", "PUBLISH"}:
        assert page in linked, f"_Sidebar.md does not link {page}"
    assert sidebar.strip()


def test_glossary_has_every_style_term() -> None:
    style = (ROOT / "docs" / "STYLE.md").read_text(encoding="utf-8")
    section = style.split("## 2. 용어", 1)[1].split("\n## ", 1)[0]
    terms = []
    for line in section.splitlines():
        if line.startswith("|") and not line.startswith("|---") and "쓰는 말" not in line:
            terms += [t.strip() for t in line.split("|")[1].split("/")]
    glossary = (WIKI / "용어집.md").read_text(encoding="utf-8")
    missing = [t for t in terms if t.split(",")[0].strip() not in glossary]
    assert not missing, f"용어집 lacks: {missing}"


def test_release_notes_index_lists_every_note() -> None:
    index = (WIKI / "릴리즈-노트.md").read_text(encoding="utf-8")
    for p in sorted((ROOT / "docs").glob("release-notes-[0-9]*.md")):
        assert p.name in index, f"릴리즈-노트 does not link {p.name}"
