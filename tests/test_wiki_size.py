"""Wiki notes have no size cap (wiki_limits): a 5 MB note saves, loads, keeps versions, is found deep inside by the
search and the warehouse, is compared, and becomes a share file; only the 100 MB safety ceiling and a limit the
person sets refuse a note, with words that say so, and nothing is ever cut."""
import re
from pathlib import Path

import pytest

from askdb import wiki, wiki_history, wiki_limits, wiki_links, wiki_share
from askdb.db import run_query
from test_wiki import API, HEADERS, client, make_project, post

ROOT = Path(__file__).parent.parent
MARK = "깊은곳표지XYZ"


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def big_text(size: int, mark: str = MARK) -> str:
    """Markdown of about `size` bytes: headings, a code fence, a table and paragraphs; `mark` near the end."""
    part = ("## 구역 {n}\n\n매출 정의와 환불 규칙을 길게 적은 문단입니다. 같은 말을 되풀이해도 저장은 그대로입니다.\n\n"
            "```sql\nSELECT {n} AS n;\n```\n\n| 열 | 값 |\n|---|---|\n| a | {n} |\n\n")
    pieces, total, n = ["# 아주 긴 노트\n\n"], 0, 0
    while total < size:
        piece = part.format(n=n)
        pieces.append(piece)
        total += len(piece.encode("utf-8"))
        n += 1
    pieces.insert(len(pieces) - 3, f"찾을 말: {mark} 여기 있습니다.\n\n")
    return "".join(pieces)


def new_note(c, title="긴 노트"):
    rel = post(c, API + "/tree/note", {"folder": "", "title": title}).json()["path"]
    return rel, c.get(f"{API}/pages/{rel}").json()["sha"]


def test_a_5_mb_note_round_trip(project, monkeypatch):
    monkeypatch.setattr(wiki_history, "GAP", 0)  # every save keeps the text before it
    text = big_text(5_000_000)
    assert len(text.encode("utf-8")) > 5_000_000
    with client(project.root.parent) as c:
        rel, sha = new_note(c)
        # save, read
        saved = post(c, f"{API}/pages/{rel}", {"action": "save", "sha": sha, "text": text})
        assert saved.status_code == 200, saved.text
        shown = c.get(f"{API}/pages/{rel}").json()
        assert shown["text"].endswith(text.rstrip("\n") + "\n") and MARK in shown["text"]
        listed = next(p for p in c.get(API).json()["pages"] if p["path"] == rel)
        assert listed["bytes"] > 5_000_000
        # a second save keeps the first as a version
        changed = text.replace(MARK, MARK + " 고침")
        again = post(c, f"{API}/pages/{rel}", {"action": "save", "sha": shown["sha"], "text": changed})
        assert again.status_code == 200, again.text
        versions = c.get(f"{API}/history/{rel}").json()["versions"]
        assert versions
        texts = [c.get(f"{API}/history/{rel}", params={"id": v["id"]}).json()["text"] for v in versions]
        assert any(MARK in t and MARK + " 고침" not in t and len(t) >= len(text) - 10 for t in texts)
        # the search finds the words near the end
        found = c.get(f"{API}/search", params={"q": MARK}).json()["results"]
        hit = next(item for item in found if item["path"] == rel)
        assert hit["where"] == "body" and hit["line"] > 50_000 and MARK in hit["excerpt"]
        # unsaved text of the same size is kept and given back whole
        kept = c.put(f"{API}/drafts/{rel}", json={"sha": again.json()["sha"], "text": changed + "끝"}, headers=HEADERS)
        assert kept.status_code == 200
        assert c.get(f"{API}/drafts/{rel}").json()["text"] == changed + "끝"
        # the two texts are compared whole: the one changed line is shown
        compared = post(c, API + "/diff", {"a": {"text": text, "name": "이 버전"}, "b": {"text": changed, "name": "지금 글"}})
        assert compared.status_code == 200, compared.text
        patch = compared.json()["patch"]["text"]
        assert f"-찾을 말: {MARK} 여기" in patch and f"+찾을 말: {MARK} 고침 여기" in patch
    # the warehouse holds all of it in chunks, the end included
    wiki.index(project)
    rows = run_query(project.warehouse, f"SELECT count(*) FROM docs.chunks WHERE source = 'wiki' AND path = '{rel}' "
                                        f"AND content LIKE '%{MARK}%'")["rows"]
    assert rows[0][0] >= 1
    # the share (and export) file holds the whole note
    built = wiki_share.build(project, rel, keywords_mode="off")  # the words as typed (no keyword marks inside)
    assert f"{MARK} 고침".encode() in built.data and built.report["bytes"] > 5_000_000


def test_the_safety_ceiling_and_a_personal_limit_refuse_with_words(project, monkeypatch):
    with client(project.root.parent) as c:
        rel, sha = new_note(c)
        before = (project.wiki / rel).read_bytes()
        monkeypatch.setattr(wiki_limits, "CEILING", 10_000)
        over = post(c, f"{API}/pages/{rel}", {"action": "save", "sha": sha, "text": "가" * 5_000})
        assert over.status_code == 413 and over.json()["code"] == "too_large"
        assert "안전 한도" in over.json()["error"] and "노트를 나누세요" in over.json()["error"]
        assert (project.wiki / rel).read_bytes() == before  # nothing written, nothing cut
        monkeypatch.undo()
        assert c.get("/api/settings/wiki").json() == {"limit": None, "ceiling": 100_000_000}
        assert c.put("/api/settings/wiki", json={"limit": 5}, headers=HEADERS).status_code == 400
        assert c.put("/api/settings/wiki", json={"limit": "많이"}, headers=HEADERS).status_code == 400
        assert c.put("/api/settings/wiki", json={"limit": 2000}, headers=HEADERS).json()["limit"] == 2000
        refused = post(c, f"{API}/pages/{rel}", {"action": "save", "sha": sha, "text": "x" * 2001})
        assert refused.status_code == 413 and "노트 크기 제한(2,000자)" in refused.json()["error"]
        assert c.get(API).json()["limits"]["edit"] == 2000
        # unsaved text over the person's limit is still kept
        assert c.put(f"{API}/drafts/{rel}", json={"sha": sha, "text": "x" * 3000}, headers=HEADERS).status_code == 200
        assert post(c, f"{API}/pages/{rel}", {"action": "save", "sha": sha, "text": "x" * 2000}).status_code == 200
        c.put("/api/settings/wiki", json={"limit": None}, headers=HEADERS)
        assert c.get(API).json()["limits"]["edit"] is None


def test_the_listing_reads_only_the_head_of_a_long_page(project, monkeypatch):
    with client(project.root.parent) as c:
        rel, sha = new_note(c)
        text = big_text(300_000, "끝자락표지")
        assert post(c, f"{API}/pages/{rel}", {"action": "save", "sha": sha, "text": text}).status_code == 200
    monkeypatch.setattr(wiki_limits, "LIST_HEAD", 50_000)
    page = next(p for p in wiki.pages(project) if p.rel == rel)
    assert page.partial and page.big and len(page.raw) == 50_000 and page.size > 300_000
    full = wiki.whole(page)
    assert not full.partial and not full.big and b"\xeb" in full.raw and "끝자락표지".encode() in full.raw
    assert page.title == "긴 노트"
    # what needs the text reads it whole: the search, the backlinks, the warehouse
    wiki_links.clear_cache(project)
    assert [r["path"] for r in wiki_links.search(project, "끝자락표지")["results"]] == [rel]
    assert any("끝자락표지" in p.raw.decode("utf-8", "replace") for p in wiki.listed(project))


def test_wiki_limits_never_cut():
    assert wiki_limits.too_large("가" * 1000) is None
    assert wiki_limits.file_sha.__doc__ and wiki_limits.CEILING == 100_000_000
    with pytest.raises(ValueError):
        wiki_limits.save_settings({"limit": 999})
    with pytest.raises(ValueError):
        wiki_limits.save_settings({})


# The old caps: none of them may come back. (The words of pictures read for the search, wiki_text, are not a note.)
OLD = [
    ("askdb/wiki.py", r"MAX_EDIT\s*=\s*60_000|200_000, 8192, 60_000"),
    ("askdb/wiki.py", r"len\(text\) > 2 \* MAX_EDIT"),
    ("askdb/wiki_fs.py", r"2 \* wiki\.MAX_EDIT|문서 한도\("),
    ("askdb/web_wiki_tree.py", r"2 \* wiki\.MAX_EDIT"),
    ("askdb/wiki_notes.py", r"본문은 \{wiki\.MAX_PAGE"),
    ("askdb/wiki_templates.py", r"200KB까지|MAX_BODY \* 4"),
    ("askdb/web_htmlapp.py", r"위키 문서 한도\(200KB\)"),
    ("askdb/wiki_assets.py", r"MAX_READ = 5_000_000"),
    ("askdb/wiki_links.py", r"MAX_TEXT = 1_000_000"),
    ("askdb/wiki_share.py", r"MAX_FILE, LARGE_FILE = 30_000_000"),
    ("askdb/wiki_history.py", r"TOTAL, GAP = 20, 30, 30_000_000"),
    ("askdb/web.py", r"MAX_WIKI = 256_000|MAX_DRAFT = 400_000"),
    ("askdb/wiki_ai.py", r"60,000자|MAX_REFS, MAX_REF_NOTES = 60_000|MAX_CHAT_EACH = 30_000|MAX_NOW = wiki\.MAX_EDIT"),
    ("askdb/wiki_ai.py", r"MAX_ASK, MAX_REPLY = 2000, 200_000"),
    ("askdb/static/wiki.js", r"MAX_BYTES = 200000|MAX_CHARS = 60000|60,000자|DIFF_SIDE"),
    ("askdb/static/wikiai.js", r"최근 내용 \$\{"),
]


@pytest.mark.parametrize("path,pattern", OLD)
def test_no_old_note_cap_is_left(path, pattern):
    assert not re.search(pattern, (ROOT / path).read_text(encoding="utf-8")), (path, pattern)


def test_no_ui_text_says_a_note_is_capped_at_the_old_sizes():
    for path in [*ROOT.glob("askdb/wiki*.py"), *ROOT.glob("askdb/web_wiki*.py"), *ROOT.glob("askdb/static/wiki*.js")]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"60,000자|200KB까지|200,000자", text), path
