"""What kind of thing a source is, without a model: the deterministic first pass of 자료 정리 (자동 정리 of the
source categories, `autoorg` through `autoorg_adapters.SourcesAdapter`).

From a source's entry and what is on disk next to it, and never from file contents:

- its kind (folder, GitHub repository, website, uploads, Outlook data file, Outlook app),
- a `.git` folder, the host of its remote or address (`github.com`, `wiki.example.com`): read from `.git/config`,
  never by running git, never by contacting the host,
- the file types inside it (counted from names, a bounded walk), 3-5 sample file names or page titles,
- words of its name and of those titles (회의록, 규정, 매출, scan ...),
- whether the path looks personal (a user's Desktop/Downloads) or shared (a network share): from the path only.

It gives a class (`CLASSES`), the default category name of that class, a confidence and a short Korean reason
(".git 폴더 + 원격 주소(github.com)": shown after the category, 'Git 저장소 · .git 폴더 + 원격 주소'). A sure class is filed by rule; an unsure one goes to the model
with `facts_line` (names, kinds, hosts, extension counts, sample titles; redacted by the engine, never contents).

`place` maps a class onto the person's own categories when one clearly means it ('git저장소' is 'Git 저장소'), only
when that category holds nothing of another class; '기타' is never matched by likeness, only by its own name.
"""
from __future__ import annotations

import configparser
import os
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

# class key -> default category name (Korean, the taxonomy offered to every project)
CLASSES = {
    "git": "Git 저장소",
    "site": "웹사이트",
    "docs": "문서(규정·보고서)",
    "talk": "회의·메일",
    "data": "표·데이터",
    "code": "코드",
    "image": "이미지·스캔",
    "other": "기타",
}
WORDS = {  # the class a word of a category name means (lower case; Korean nouns as they are)
    "git": {"git", "깃", "저장소", "repo", "repos", "repository", "repositories", "github", "gitlab", "레포", "리포"},
    "site": {"웹사이트", "웹", "사이트", "site", "sites", "website", "websites", "web", "홈페이지", "url", "링크"},
    "docs": {"문서", "규정", "보고서", "매뉴얼", "지침", "정책", "docs", "doc", "document", "documents", "report",
             "reports", "manual", "manuals", "policy", "가이드", "guide", "명세"},
    "talk": {"회의", "회의록", "메일", "mail", "email", "e-mail", "메일함", "meeting", "meetings", "minutes", "대화",
             "채팅", "chat", "outlook", "아웃룩"},
    "data": {"표", "데이터", "data", "dataset", "csv", "엑셀", "excel", "통계", "db", "database", "데이터베이스",
             "스프레드시트", "spreadsheet", "매출", "sales"},
    "code": {"코드", "code", "소스", "source", "sources", "src", "개발", "dev", "프로그램", "스크립트", "script"},
    "image": {"이미지", "스캔", "사진", "image", "images", "scan", "scans", "photo", "photos", "그림", "picture", "pictures"},
    "other": {"기타", "misc", "etc", "other", "others"},
}
EXT = {
    "docs": {"md", "markdown", "txt", "doc", "docx", "hwp", "hwpx", "pdf", "ppt", "pptx", "odt", "odp", "rtf", "html",
             "htm", "key", "pages", "epub", "rst", "adoc"},
    "data": {"csv", "tsv", "xlsx", "xls", "xlsm", "xlsb", "ods", "parquet", "sqlite", "sqlite3", "db", "duckdb",
             "sav", "dta", "feather", "numbers"},
    "code": {"py", "js", "mjs", "ts", "tsx", "jsx", "java", "go", "c", "h", "cc", "cpp", "hpp", "cs", "rb", "php",
             "rs", "kt", "kts", "swift", "scala", "sh", "bash", "ps1", "bat", "sql", "vue", "svelte", "css", "scss",
             "m", "mm", "r", "lua", "pl", "dart", "toml", "gradle", "ipynb", "yml", "yaml"},
    "image": {"png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff", "heic", "heif", "webp", "raw", "cr2", "nef"},
    "mail": {"eml", "msg", "mbox", "pst", "ost", "emlx"},
    "log": {"log", "out", "err", "trace"},
    "archive": {"zip", "7z", "rar", "tar", "gz", "tgz", "bz2", "xz", "alz", "egg"},
}
GIT_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "gitea.com", "codeberg.org", "dev.azure.com")
HINTS = [  # (class, pattern of a name or title, the word shown)
    ("talk", re.compile(r"회의|미팅|meeting|minutes|회의록|메일|mail|outlook|채팅|대화|카카오톡|kakao|slack|teams", re.I), "회의·메일"),
    ("docs", re.compile(r"규정|보고서|매뉴얼|지침|정책|가이드|안내|제안서|기획서|manual|report|policy|guide|handbook", re.I), "규정·보고서"),
    ("data", re.compile(r"데이터|매출|통계|실적|재고|고객|주문|data|sales|stat|inventory|orders?|customers?", re.I), "데이터"),
    ("image", re.compile(r"스캔|사진|이미지|scan|photo|image|영수증|명함", re.I), "스캔·사진"),
    ("code", re.compile(r"(^|[^a-z])(src|code|소스|코드|개발|script)([^a-z]|$)", re.I), "코드"),
    ("other", re.compile(r"로그|(^|[^a-z])logs?([^a-z]|$)|백업|backup|압축|archive", re.I), "로그·보관"),
]
SKIP_DIRS = {".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode", "dist",
             "build", ".cache", "$recycle.bin", "system volume information"}
SKIP_FILES = {".ds_store", "thumbs.db", "desktop.ini", ".gitignore", ".gitattributes", ".gitkeep"}
MAX_FILES = 600  # file names looked at in one source
MAX_DEPTH = 4
SOURCE_SECONDS = 0.25  # time one source's walk may take
SURE, LIKELY, HINTED = 0.95, 0.82, 0.55  # confidences: by kind, by a dominant file type, by a word only
_CACHE: dict = {}  # (source name, kind, place, mtime) -> Facts


@dataclass
class Facts:
    name: str
    kind: str  # the entry's type, plus "mailbox" for an Outlook data file
    host: str = ""
    git: bool = False
    remote: str = ""  # host of the git remote, when there is one
    exts: Counter = field(default_factory=Counter)
    samples: list[str] = field(default_factory=list)  # file stems or page titles
    files: int = 0
    where: str = ""  # "personal", "shared" or ""
    walked: bool = False  # the folder could be read


@dataclass
class Guess:
    cls: str  # a key of CLASSES, "" when nothing is known
    confidence: float
    reason: str

    @property
    def name(self) -> str:
        return CLASSES.get(self.cls, "")


def norm_words(text: str) -> set[str]:
    text = unicodedata.normalize("NFKC", str(text)).casefold()
    return set(re.findall(r"[가-힣]+|[a-z][a-z0-9+-]*", text))


def _host(url: str) -> str:
    try:
        return (urlsplit(str(url)).hostname or "").lower()
    except ValueError:
        return ""


def _remote_host(root: Path) -> str:
    """The host of `origin` (or the first remote) in `.git/config`; '' when there is none. Read only, no git call."""
    config = root / ".git" / "config"
    try:
        if not config.is_file() or config.stat().st_size > 256_000:
            return ""
        parser = configparser.ConfigParser(strict=False, interpolation=None)
        parser.read_string(config.read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        return ""
    remotes = [s for s in parser.sections() if s.startswith('remote "')]
    remotes.sort(key=lambda s: s != 'remote "origin"')
    for section in remotes:
        url = parser.get(section, "url", fallback="")
        scp = re.match(r"^[\w.-]+@([\w.-]+):", url)  # git@github.com:owner/repo.git
        host = scp.group(1).lower() if scp else _host(url)
        if host:
            return host
    return ""


def _where(path: str) -> str:
    low = path.replace("\\", "/").lower()
    if low.startswith("//") or low.startswith("/volumes/") or re.match(r"^[a-z]:/(?!users/)", low) and not low.startswith("c:/"):
        return "shared"
    if re.search(r"/(users|home)/[^/]+/(desktop|downloads|documents|바탕 화면|다운로드|문서)(/|$)", low):
        return "personal"
    return ""


def _walk(root: Path, facts: Facts, deadline: float) -> None:
    """Counts file types under `root`: names only, bounded in files, depth and time."""
    stack = [(root, 0)]
    while stack and facts.files < MAX_FILES and time.monotonic() < deadline:
        folder, depth = stack.pop()
        try:
            with os.scandir(folder) as entries:
                listed = sorted(entries, key=lambda e: e.name)
        except OSError:
            continue
        facts.walked = True
        for entry in listed:
            low = entry.name.lower()
            try:
                if entry.is_dir(follow_symlinks=False):
                    if low == ".git" and depth == 0:
                        facts.git = True
                    elif depth < MAX_DEPTH and low not in SKIP_DIRS and not low.startswith("."):
                        stack.append((Path(entry.path), depth + 1))
                    continue
                if depth == 0 and low == ".git":  # a worktree's .git file
                    facts.git = True
                    continue
            except OSError:
                continue
            if low in SKIP_FILES or low.startswith("~$") or low.startswith("."):
                continue
            stem, dot, ext = entry.name.rpartition(".")
            ext = ext.lower() if dot and stem else ""
            if ext.isdigit() and "." in stem:  # app.log.1
                stem, _, ext = stem.rpartition(".")
                ext = ext.lower()
            facts.exts[ext or "(없음)"] += 1
            facts.files += 1
            if len(facts.samples) < 5 and stem and ext not in EXT["code"] and len(stem) <= 60:
                facts.samples.append(stem)
            if facts.files >= MAX_FILES:
                break


def _site_titles(project, source: dict) -> list[str]:
    import csv

    folder = str(source.get("dir") or "")
    if not re.fullmatch(r"[\w-]+", folder):
        return []
    pages = project.sites / folder / "pages.csv"
    try:
        with pages.open(encoding="utf-8", newline="") as handle:
            return [row["title"].strip()[:80] for row, _ in zip(csv.DictReader(handle), range(40))
                    if (row.get("title") or "").strip()][:5]
    except (OSError, csv.Error, UnicodeError, KeyError):
        return []


def facts_of(project, source: dict, budget: float = SOURCE_SECONDS) -> Facts:
    """What can be known of a source without reading any file's contents."""
    from . import sources as sources_mod

    kind = str(source.get("type") or "")
    name = str(source.get("name") or "")
    if kind == "folder" and source.get("file"):
        kind = "mailbox"
    place = str(source.get("path") or source.get("url") or source.get("dir") or "")
    root = None
    if kind in ("folder", "files", "github"):
        try:
            root = sources_mod.local_root(project, source)
        except Exception:
            root = None
    try:
        stamp = root.stat().st_mtime_ns if root is not None else 0
    except OSError:
        stamp = 0
    key = (name, kind, place, stamp)
    if key in _CACHE:
        return _CACHE[key]
    facts = Facts(name=name, kind=kind)
    if kind in ("site", "github"):
        facts.host = _host(source.get("url") or "")
    if kind == "github":
        facts.git, facts.remote = True, facts.host
    if kind == "site":
        facts.samples = _site_titles(project, source)
    if kind == "mailbox":
        facts.exts[Path(str(source.get("file"))).suffix.lower().lstrip(".") or "pst"] += 1
        facts.files = 1
    if kind in ("folder", "mailbox"):
        facts.where = _where(str(source.get("path") or ""))
    if root is not None and kind != "mailbox":
        _walk(root, facts, time.monotonic() + max(0.0, budget))
        if facts.git and not facts.remote and kind == "folder":
            facts.remote = _remote_host(root)
    if len(_CACHE) > 5000:
        _CACHE.clear()
    _CACHE[key] = facts
    return facts


def _share(facts: Facts, group: str) -> tuple[float, int]:
    n = sum(c for e, c in facts.exts.items() if e in EXT[group])
    total = sum(facts.exts.values())
    return (n / total if total else 0.0), n


def _top_exts(facts: Facts, group: str | None = None, most: int = 3) -> str:
    found = [(e, c) for e, c in facts.exts.most_common() if group is None or e in EXT[group]][:most]
    return ", ".join(f"{e} {c}" for e, c in found)


def _hint(texts: list[str]) -> tuple[str, str] | None:
    """The class the words of a name and of titles point at: (class, the word shown)."""
    scores: Counter = Counter()
    word = {}
    for n, text in enumerate(texts):
        for cls, pattern, _ in HINTS:
            found = pattern.search(text)
            if found:
                scores[cls] += 3 if n == 0 else 1  # the source's own name counts more than a file's
                word.setdefault(cls, found.group(0).strip(" _-/") or found.group(0))
    if not scores:
        return None
    (best, top), *rest = scores.most_common()
    if rest and rest[0][1] == top:
        return None
    return best, word[best]


def classify(facts: Facts) -> Guess:
    """The class of a source, how sure, and why (shown to the person)."""
    if facts.kind == "github" or facts.git:
        host = facts.remote or facts.host
        if facts.kind == "github":
            why = f"{'GitHub' if host == 'github.com' else '저장소'} 주소({host or '원격'})"
        else:
            why = ".git 폴더" + (f" + 원격 주소({host})" if host else "")
        return Guess("git", SURE, why)
    if facts.kind == "site":
        if facts.host in GIT_HOSTS:
            return Guess("git", LIKELY, f"저장소 주소({facts.host})")
        return Guess("site", SURE, f"웹사이트 주소({facts.host or '?'})")
    if facts.kind in ("mailbox", "outlook-live"):
        return Guess("talk", SURE, "Outlook " + ("데이터 파일" if facts.kind == "mailbox" else "앱의 메일"))
    hint = _hint([facts.name, *facts.samples])
    total = sum(facts.exts.values())
    if total:
        for group, cls, floor, label in (("mail", "talk", 0.5, "메일 파일"), ("data", "data", 0.5, "표 파일"),
                                         ("image", "image", 0.6, "그림 파일"), ("code", "code", 0.5, "코드 파일"),
                                         ("log", "other", 0.5, "로그 파일"), ("archive", "other", 0.5, "압축 파일")):
            share, n = _share(facts, group)
            if share >= floor:
                return Guess(cls, LIKELY, f"{label} {_top_exts(facts, group)}")
        share, n = _share(facts, "docs")
        if share >= 0.5:
            if hint and hint[0] == "talk":
                return Guess("talk", LIKELY, f"이름·제목에 ‘{hint[1]}’, 문서 {n}개")
            if hint and hint[0] == "image" and facts.exts.get("pdf", 0) >= n / 2:
                return Guess("image", LIKELY, f"스캔 이름의 PDF {facts.exts['pdf']}개")
            said = f"이름·제목에 ‘{hint[1]}’, " if hint and hint[0] == "docs" else ""
            return Guess("docs", LIKELY, f"{said}문서 파일 {_top_exts(facts, 'docs')}")
    if hint:
        return Guess(hint[0], HINTED, f"이름에 ‘{hint[1]}’")
    if facts.kind == "files" and not total:
        return Guess("", 0.0, "올린 파일이 아직 없음")
    return Guess("", 0.0, "종류를 정할 단서가 부족함")


KIND_WORDS = {"folder": "폴더", "github": "GitHub 저장소", "site": "웹사이트", "files": "올린 파일",
              "mailbox": "Outlook 데이터 파일", "outlook-live": "Outlook 앱"}


def facts_line(facts: Facts, guess: Guess) -> str:
    """The compact table row the model sees for an unsure source: no contents, no full paths, no addresses."""
    parts = [f"종류 {KIND_WORDS.get(facts.kind, facts.kind)}"]
    if facts.git:
        parts.append(".git 있음")
    if facts.remote or facts.host:
        parts.append(f"호스트 {facts.remote or facts.host}")
    if facts.exts:
        parts.append(f"파일 {facts.files}{'+' if facts.files >= MAX_FILES else ''}개: {_top_exts(facts, None, 5)}")
    elif facts.kind in ("folder", "files"):
        parts.append("파일 없음" if facts.walked else "폴더를 읽을 수 없음")
    if facts.samples:
        parts.append("예: " + ", ".join(s[:30] for s in facts.samples[:5]))
    if facts.where:
        parts.append({"personal": "개인 폴더로 보임", "shared": "공유 위치로 보임"}[facts.where])
    if guess.cls:
        parts.append(f"추정 {guess.name}")
    return " | ".join(parts)


# --- the person's own categories ----------------------------------------------------------------------------

def classes_of_name(name: str) -> set[str]:
    """The classes a category name means by its words. '기타' only by its own words."""
    words = norm_words(name)
    found = {cls for cls, vocabulary in WORDS.items() if words & vocabulary}
    for cls, default in CLASSES.items():  # 'Git저장소', '표 데이터': the default name with other spacing
        if re.sub(r"[\s()·・.,_-]+", "", unicodedata.normalize("NFKC", name).casefold()) == \
                re.sub(r"[\s()·・.,_-]+", "", default.casefold()):
            found.add(cls)
    return found


def place(cls: str, folders: list, members: dict[str, set[str]]) -> str | None:
    """The person's category that means `cls`, or None. `folders`: [(id, name, depth)]; `members`: folder id ->
    the classes of the sources the person (not the AI) filed there. A category qualifies when its name means this
    class and no other, and it holds no source of another class. '기타' only by its own name."""
    if not cls:
        return None
    if cls == "other":
        found = [f for f in folders if re.sub(r"\s+", "", f[1]).casefold() in ("기타", "misc", "etc", "other")]
        return min(found, key=lambda f: (f[2], f[1]))[0] if found else None
    found = []
    for fid, name, depth in folders:
        meant = classes_of_name(name)
        if meant != {cls}:
            continue
        held = members.get(fid, set()) - {""}
        if held and held != {cls}:
            continue
        exact = re.sub(r"[\s()·・.,_-]+", "", name.casefold()) == re.sub(r"[\s()·・.,_-]+", "", CLASSES[cls].casefold())
        found.append((not exact, -len(held), depth, name, fid))
    if found:
        return min(found)[-1]
    # A category with exactly the default name is that class whatever the person put in it: never a second one
    same = [f for f in folders if re.sub(r"[\s()·・.,_-]+", "", f[1].casefold()) == re.sub(r"[\s()·・.,_-]+", "", CLASSES[cls].casefold())]
    return min(same, key=lambda f: (f[2], f[1]))[0] if same else None
