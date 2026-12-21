"""One wiki note as a file (design wiki share §1, §4 A1-A8). The file leaves the person's PC, so what is
tested is that nothing goes with it that was not on the page as it reads: no secret, no path, no other
note, no picture waiting to be erased, and nothing that runs or calls out."""
from __future__ import annotations

import base64
import datetime as dt
import html
import json
import os
import re
from html.parser import HTMLParser

import pytest

from askdb import faithful, md, web, web_share, wiki, wiki_assets as assets, wiki_share
from tests.test_wiki_assets import API, BASE, client, gif, jpg, png, project  # noqa: F401

SHARE = API + "/share"
DAY = dt.date(2026, 12, 13)

SECRETS = {
    "private key": "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA1234567890\n-----END RSA PRIVATE KEY-----",
    "api token": "sk-AbCdEfGhIjKlMnOpQrStUvWx",
    "github": "ghp_" + "a1B2c3D4e5" * 4,
    "aws": "AKIAIOSFODNN7EXAMPLE",
    "slack": "xoxb-123456789012-abcdefghij",
    "address": "postgres://admin:S3cretPassw0rd@db.internal:5432/sales",
    "assignment": "password = hunter2hunter2",
    "xml": "<password>xmlSecret99</password>",
    "config": 'key="DbPassword" value="cfgSecret77"',
}
HIDDEN = ("MIIEowIBAAKCAQEA1234567890", "sk-AbCdEfGhIjKlMnOpQrStUvWx", "a1B2c3D4e5a1B2c3D4e5", "AKIAIOSFODNN7EXAMPLE",
          "123456789012-abcdefghij", "S3cretPassw0rd", "hunter2hunter2", "xmlSecret99", "cfgSecret77")


def write(project, rel, body, head=None):
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    head = "---\ntitle: 매출 정의\nstatus: draft\n---\n" if head is None else head
    path.write_text(head + body, encoding="utf-8")
    return rel


def built(project, body, rel="노트/매출.md", head=None):
    write(project, rel, body, head)
    return wiki_share.build(project, rel, DAY)


class Parsed(HTMLParser):
    def __init__(self, data: bytes):
        super().__init__()
        self.tags, self.attrs, self.words, self.hrefs, self.srcs = [], [], [], [], []
        self.feed(data.decode("utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        for name, value in attrs:
            self.attrs.append((tag, name, value or ""))
            if name == "href":
                self.hrefs.append(value)
            if name == "src":
                self.srcs.append(value)

    def handle_data(self, data):
        self.words.append(data)

    @property
    def text(self):
        return "".join(self.words)


HEAD_TAGS = {"html", "head", "meta", "title", "style", "body"}


def safe(data: bytes) -> Parsed:
    """What every file must be, whatever the page held."""
    found = Parsed(data)
    running = 'class="fx-frame"' in data.decode()  # a web app of the note runs in the chat's sandbox (faithful.View)
    assert set(found.tags) <= wiki_share.TAGS | faithful.TAGS | HEAD_TAGS | ({"script"} if running else set())
    assert found.tags.count("style") == 1 and found.tags.count("meta") == (7 if running else 6)
    assert found.tags.count("script") == (1 if running else 0)  # the page's resize handler, with its nonce
    for tag, name, value in found.attrs:
        assert not name.startswith("on"), (tag, name)
        assert name != "style"
        assert not (tag == "iframe" and name == "sandbox") or value == faithful.SANDBOX
    assert "allow-same-origin" not in data.decode()
    assert all(re.match(r"(?i)(https?://|mailto:)", h) for h in found.hrefs), found.hrefs
    assert all(s.startswith("data:image/") for s in found.srcs)
    text = data.decode()
    policies = [html.unescape(p) for p in re.findall(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', text)]
    assert policies and all(p.startswith("default-src 'none'; script-src ") for p in policies)
    assert running or policies == ["default-src 'none'; script-src 'none'; " + faithful.View.WALLS]
    style = text.split("<style>")[1].split("</style>")[0]
    assert style.startswith(wiki_share.STYLE) and "url(" not in style and "@import" not in style
    return found


def stored(project, data):
    return assets.store(project, data)["name"]


# --- the plain file -----------------------------------------------------------------------------

def test_a_note_as_it_reads(project):
    name = stored(project, png())
    body = ("# 매출 정의\n\n첫 줄\n둘째 줄 **굵게** *기울임* ~~취소~~ ==표시== `a < b` #태그\n\n"
            "## 조건\n\n- [ ] 할 일\n- [x] 끝난 일\n  1. 하위\n\n"
            "3. 셋\n4. 넷\n\n| 월 | 금액 |\n|---|---|\n| 1월 | 1,200 |\n| 2월 | 300 |\n\n"
            "> [!warn] 확인할 것\n> 환불은 뺍니다.\n\n> 인용\n\n```html\n<script>alert(1)</script>\n```\n\n---\n\n"
            f"![화면|300](../assets/{name})\n\n[안내](https://example.com/a?b=1&c=2) <mailto:a@b.kr>\n")
    made = built(project, body)
    found, text = safe(made.data), made.data.decode()
    assert made.name == "매출_정의.html"
    assert text.startswith('<!doctype html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">')
    assert text.count("<h1>") == 1 and "<h1>매출 정의</h1>" in text  # the heading that repeats the title is not twice
    assert "첫 줄<br>둘째 줄 <strong>굵게</strong> <em>기울임</em> <del>취소</del> <mark>표시</mark> <code>a &lt; b</code> #태그" in text
    assert "<li>☐ 할 일" in text and "<li>☑ 끝난 일<ol><li>하위" in text and '<ol start="3"><li>셋' in text
    assert '<div class="scroll"><table><thead><tr><th>월</th><th class="r">금액</th>' in text
    assert '<div class="callout warn"><p class="head">주의 · 확인할 것</p><p>환불은 뺍니다.</p></div>' in text
    assert "<blockquote><p>인용</p></blockquote>" in text and "<hr>" in text
    # a fence is coloured with classed spans; the markup stays escaped text
    assert '<pre><code><span class="t-t">&lt;script&gt;</span>' in text and "<script>" not in text.split("<body>")[1]
    assert f'<img src="data:image/png;base64,{base64.b64encode(png()).decode()}" alt="화면" width="300">' in text
    assert found.hrefs == ["https://example.com/a?b=1&c=2", "mailto:a@b.kr"]
    assert '<a href="https://example.com/a?b=1&amp;c=2" rel="noreferrer noopener">안내</a>' in text
    assert "askdb에서 내보낸 노트 · 2026-12-13" in text
    report = made.report
    assert (report["pictures"], report["picture_bytes"], report["tables"]) == (1, len(png()), 1)
    assert report["bytes"] == len(made.data) and not report["large"] and not report["masks"]
    assert made.source_sha == wiki.sha((project.wiki / "노트/매출.md").read_bytes())


def test_front_matter_other_notes_and_project_stay_behind(project):
    write(project, "terms/환불.md", "비공개 환불 본문입니다\n", "---\ntitle: 환불\n---\n")
    head = ("---\ntitle: 순매출\nkind: term\nstatus: reviewed\naliases: [별명비밀]\ntags: [태그비밀]\n"
            "updated: '2026-11-02'\nbuilt_from: 빌드키\nauto_sha: deadbeef\nsources:\n"
            "- source: 사내자료\n  path: 재무/내부_경로.xlsx\n  lines: 1-3\n---\n")
    made = built(project, "<!-- askdb:auto:start 표시 -->\n순매출은 [[환불]]을 뺀 값. [환불 문서](../terms/환불.md) "
                          "[파일](file:///Users/me/secret.txt) [[환불#기준|환불 기준]] [[#조건]] `[[코드]]`\n"
                          "<!-- askdb:auto:end -->\n", "terms/순매출.md", head)
    text = made.data.decode()
    safe(made.data)
    for gone in ("별명비밀", "태그비밀", "빌드키", "deadbeef", "사내자료", "내부_경로", "reviewed", "비공개 환불 본문",
                 "../terms", "file:", "secret.txt", "askdb:auto", "환불.md", str(project.root), "shop",
                 os.path.basename(os.path.expanduser("~"))):
        assert gone not in text, gone
    assert '<p class="meta">고친 날 2026-11-02</p>' in text
    assert "순매출은 환불을 뺀 값. 환불 문서 파일 환불 기준 조건 <code>[[코드]]</code>" in text
    assert made.report["wiki_links"] == 3 and made.report["page_links"] == 2 and not made.report["evidence"]


@pytest.mark.parametrize("head", [
    "---\nsources: [a\ntags: 태그비밀\n---\n",                  # YAML that does not parse
    "---\n" + "x: 1\n" * 3000 + "sources: s\n---\n",            # longer than front matter may be
    "\n---\nsources: 비밀경로\n---\n",                           # not at the very start
    "---\nsources: 비밀경로\n",                                  # never closed
])
def test_front_matter_that_cannot_be_read_stops_the_export(project, head):
    with pytest.raises(wiki_share.ShareError) as refused:
        built(project, "본문\n", head=head)
    assert "문서 정보" in str(refused.value)


def test_a_date_that_is_not_one_is_left_out(project):
    made = built(project, "본문\n", head="---\ntitle: t\nupdated: /Users/me/x\n---\n")
    assert b"/Users/me" not in made.data and b'class="meta"' not in made.data


BUILT = ("<!-- askdb:auto:start 표시 -->\n# 매출 정의\n\n순매출은 환불을 뺀 값이다 [1]\n\n## 근거\n"
         "1. 사내자료/재무/정책.md 3~4행: \"환불은 password = quoteSecret99 뺀다\"\n\n## 관련\n- [[환불]]\n"
         "<!-- askdb:auto:end -->\n\n" + wiki.MEMO)


def test_the_evidence_of_a_built_page_stays_behind_unless_asked_for(project):
    made = built(project, BUILT)
    text, found = made.data.decode(), safe(made.data)
    for gone in ("사내자료", "정책.md", "3~4행", "근거", "quoteSecret99", "사람이 쓰는 곳", "메모"):
        assert gone not in text, gone
    assert "순매출은 환불을 뺀 값이다 [1]" in found.text and "<h2>관련</h2>" in text and "환불" in found.text
    assert made.report["evidence"] and not made.report["evidence_in"] and made.report["masks"] == 0
    asked = wiki_share.build(project, "노트/매출.md", DAY, evidence=True)
    text = asked.data.decode()
    assert "<h2>근거</h2>" in text and "사내자료/재무/정책.md 3~4행" in text and "quoteSecret99" not in text
    assert asked.report["evidence"] and asked.report["evidence_in"] and asked.report["masks"] == 1
    mine = built(project, BUILT.replace(wiki.MEMO, "## 메모\n내가 쓴 메모\n"))
    assert "<h2>메모</h2><p>내가 쓴 메모</p>" in mine.data.decode()


@pytest.mark.parametrize("own", [
    "# 근거\n내 근거", "## 근거 자료\n내 근거", "## 근거 ##\n내 근거", "### 근거\n내 근거", "##근거\n내 근거",
    "```\n## 근거\n내 근거\n```", "## 근거\n1. 자료/a.md\n\n## 내 절\n내 근거",
    "## 근거\n1. 자료/a.md\n# 내 장\n내 근거", "## 근거\n1. 자료/a.md\n\n## 다음\n\n## 근거\n내 근거"])
def test_a_section_of_ones_own_is_not_taken_for_the_evidence(project, own):
    made = built(project, "본문\n\n" + own + "\n")
    assert "내 근거" in Parsed(made.data).text and "자료/a.md" not in made.data.decode()
    assert made.report["evidence"] == own.startswith("## 근거\n")


def test_the_evidence_is_found_as_the_screen_finds_it():
    script = (web.STATIC / "wikitext.js").read_text(encoding="utf-8")
    assert r"/^##\s+근거\s*$/" in script and r"/^#{1,2}\s/" in script  # the rule evidence_range follows
    lines = ["a", "## 근거", "1. x", "### 더", "## 관련", "b"]
    assert wiki_share.evidence_range(lines) == (1, 4)
    assert wiki_share.evidence_range(["## 근거\ufeff", "x"]) == (0, 2)
    assert wiki_share.evidence_range(["~~~", "## 근거", "~~~", "## 근거", "x"]) == (3, 5)


# --- secrets ------------------------------------------------------------------------------------

def test_every_kind_of_secret_is_masked_wherever_it_stands(project):
    values = list(SECRETS.values())
    body = "\n\n".join(values)
    body += "\n\n| 열 |\n|---|\n| password = hunter2hunter2 |\n\n```\n" + "\n".join(values) + "\n```\n\n"
    body += ("[링크](postgres://admin:S3cretPassw0rd@db.internal/x) "
             "[web](https://admin:S3cretPassw0rd@example.com/) [q](https://example.com/?token=hunter2hunter2) "
             "[e](https://example.com/?pass%77ord=hunter2hunter2) ![password=hunter2hunter2](x.png)\n\n"
             "> [!note] password=hunter2hunter2\n\n"
             f"- {SECRETS['aws']}\n- [[{SECRETS['api token']}]] [[x|password: hunter2hunter2]]\n")
    head = "---\ntitle: 'password: titleSecret123'\n---\n"
    made = built(project, body, head=head)
    safe(made.data)
    for value in (*HIDDEN, "titleSecret123"):
        assert value not in made.data.decode(), value
        assert value not in made.name
    assert made.report["masks"] >= len(SECRETS)


@pytest.mark.parametrize("body,value", [
    ("키 sk-AbCdEfGhIj==KlMnOpQrStUvWx== 끝", "KlMnOpQrStUvWx"),
    ("==sk-AbCdEfGhIj==KlMnOpQrStUvWx 끝", "KlMnOpQrStUvWx"),
    ("키 sk\\-AbCdEfGhIjKlMnOpQrStUvWx 끝", "AbCdEfGhIjKlMnOpQrStUvWx"),
    ("키 sk-**AbCdEfGhIjKlMnOpQrStUvWx** 끝", "AbCdEfGhIjKlMnOpQrStUvWx"),
    ("AKIA*IOSFODNN7EXAMPLE* 끝", "IOSFODNN7EXAMPLE"),
    ("postgres://u\\:topSecret99@host/db", "topSecret99"),
    ("| a |\n|---|\n| AKIA\\IOSFODNN7EXAMPLE AKIA\\_ sk\\-AbCdEfGhIjKlMnOpQrStUvWx |", "AbCdEfGhIjKlMnOpQrStUvWx"),
])
def test_a_secret_split_by_markdown_marks_is_masked_in_what_is_shown(project, body, value):
    made = built(project, body + "\n")
    assert value not in Parsed(made.data).text and made.report["masks"] >= 1


def test_a_title_from_a_heading_with_its_secret_split_by_marks(project):
    made = built(project, "# 키 sk-**AbCdEfGhIjKlMnOpQrStUvWx**\n\n본문\n", head="")
    assert "AbCdEfGhIjKlMnOpQrStUvWx" not in made.data.decode() and "AbCdEfGhIjKlMnOpQrStUvWx" not in made.name
    assert made.report["masks"] >= 1


# --- hostile text -------------------------------------------------------------------------------

HOSTILE = """<script>fetch("http://t/x")</script> <img src=x onerror=alert(1)> <iframe src=http://t></iframe>
<meta http-equiv="refresh" content="0;url=http://t"> </style></title></body>

[a](javascript:alert(1)) [b](JAVASCRIPT:alert(1)) [c](data:text/html,<script>) [d](vbscript:x) [e](//t/x)
[f](https://t/"onmouseover="alert(1)) <https://t/"><script>> [g](http://t/x "onclick=alert(1)")

![r](http://t/pixel.png) ![s](//t/p.png) ![t](data:image/svg+xml,<svg onload=alert(1)>) ![u](../../local/x.png)
![v](/etc/passwd) ![w](../assets/../../local/secret.png) ![x](..%2f..%2flocal) ![" onload="alert(1)](y.png)

# <img src=x onerror=alert(1)>

| <script> | "><img> |
|---|---|
| <svg onload=x> | &lt;b&gt; |

- <a href="http://t">x</a>
> [!note] <script>alert(1)</script>
> <b onclick=x>y</b>

```"><script>alert(1)</script>
</code></pre><script>alert(2)</script>
```

<!-- hidden --> ==<script>== **<object data=x>** `<script>`
"""


def test_nothing_in_a_note_becomes_markup(project):
    made = built(project, HOSTILE, head="---\ntitle: '</title><script>alert(1)</script>'\n---\n")
    found = safe(made.data)
    assert not {"script", "iframe", "object", "svg", "form", "link", "base"} & set(found.tags)
    assert "img" not in found.tags
    assert all(h.startswith(("https://t/", "http://t")) for h in found.hrefs), found.hrefs  # web addresses only
    assert not any("<" in h for h in found.hrefs)
    assert "<script>fetch" in found.text  # shown as the words that were typed
    assert made.report["outside"] >= 6
    assert "/" not in made.name and "<" not in made.name


@pytest.mark.parametrize("bad", [
    "<script>x</script>", "<p onclick=x>a</p>", '<p style="a">', '<p class="other">', '<a href="javascript:x">',
    '<img src="http://t/x">', '<img src="data:image/svg+xml;base64,AAAA">', "<!-- c -->", "<!doctype html>",
    '<a href="https://t" target="_blank">', "</object>", '<iframe src="https://t"></iframe>',
    '<iframe class="fx-frame" sandbox="allow-scripts allow-forms allow-same-origin" srcdoc="x"></iframe>', "<?pi ?>"])
def test_the_check_refuses_what_is_not_on_the_list(bad):
    with pytest.raises(wiki_share.ShareError):
        wiki_share.check("<p>a</p>" + bad)


def test_the_build_fails_closed_on_markup_it_did_not_expect(project, monkeypatch):
    monkeypatch.setattr(wiki_share._Draw, "inline", lambda self, text: "<script>x</script>")
    with pytest.raises(wiki_share.ShareError):
        built(project, "본문\n")
    monkeypatch.undo()
    monkeypatch.setattr(md, "blocks", lambda text: [{"type": "새 종류"}])
    with pytest.raises(wiki_share.ShareError):
        built(project, "본문\n")


@pytest.mark.parametrize("body", ["[" * 20000, "![" * 20000, "[![" * 5000 + "](a)" * 5000,
                                  "[a](" + " " * 100000, "![a](x " + " " * 100000, "==" * 40000,
                                  "> " * 3000 + "x", "`" * 50000, "[[" * 20000])
def test_hostile_shapes_do_not_hang(project, body):
    safe(built(project, body + "\n").data)


# --- pictures and documents ---------------------------------------------------------------------

def test_pictures_only_by_their_stored_names(project, tmp_path):
    name = stored(project, png())
    (project.local / "secret.png").parent.mkdir(exist_ok=True)
    (project.local / "secret.png").write_bytes(png(extra=b"LOCALSECRET"))
    outside = tmp_path / "outside.png"
    outside.write_bytes(png(extra=b"OUTSIDESECRET"))
    link = "a" * 20 + ".png"
    os.symlink(outside, project.wiki / "assets" / link)
    fake = "b" * 20 + ".png"
    (project.wiki / "assets" / fake).write_bytes(b"<svg>not a picture</svg>")
    bodies = [f"![a](../assets/{link})", f"![b](../assets/{fake})", "![c](../../local/secret.png)",
              f"![d]({project.local / 'secret.png'})", "![e](%2e%2e/%2e%2e/local/secret.png)",
              f"![f](../assets/{'c' * 20}.png)", f"![g](assets/{name})",  # from a folder: not the top assets
              f"![h](../assets/{name}?x=1)", f"![i](file://{outside})"]
    made = built(project, "\n\n".join(bodies) + "\n")
    found = safe(made.data)
    assert not found.srcs and made.report["pictures"] == 0
    for gone in (b"LOCALSECRET", b"OUTSIDESECRET", b"secret.png", b"outside", base64.b64encode(b"<svg>not")[:8]):
        assert gone not in made.data
    assert made.report["missing"] == 3 and made.report["outside"] == 6
    assert "[그림: a]" in made.data.decode()


def test_pictures_as_the_screen_reads_them(project):
    name = stored(project, gif())
    stem, ext = name.split(".")
    body = (f"![a]({'../assets/' + name} \"제목\")\n\n![b](<../assets/{name}>)\n\n![c](../assets/{stem}\\.{ext})\n\n"
            f"[![d](../assets/{name})](https://example.com/)\n\n| 그림 |\n|---|\n| ![e\\|120](../assets/{name}) |\n\n"
            f"![원본|5000](../assets/{name})\n\n![너비|12001](../assets/{name})\n")
    made = built(project, body)
    found = safe(made.data)
    assert len(found.srcs) == 7 and made.report["pictures"] == 1 and made.report["picture_bytes"] == len(gif())
    assert 'alt="원본" width="5000"' in made.data.decode()
    assert 'alt="e" width="120"' in made.data.decode() and 'alt="너비">' in made.data.decode()
    assert found.hrefs == ["https://example.com/"]


def test_a_picture_waiting_to_be_erased_is_not_sent(project):
    old, new = stored(project, png(extra=b"ORIGINAL-WITH-FACE")), stored(project, png(extra=b"BLURRED"))
    write(project, "노트/매출.md", f"![a](../assets/{new})\n")
    assets.retire(project, old, new, "노트/매출.md")
    other = built(project, f"![a](../assets/{old})\n![b](../assets/{new})\n", "노트/다른.md")
    text = other.data.decode()
    assert base64.b64encode(png(extra=b"ORIGINAL-WITH-FACE")).decode() not in text
    assert wiki_share.RETIRED_WORDS in text and other.report["retired"] == 1 and other.report["pictures"] == 1
    mine = wiki_share.build(project, "노트/매출.md", DAY)
    assert base64.b64encode(png(extra=b"BLURRED")).decode() in mine.data.decode()
    assert base64.b64encode(png(extra=b"ORIGINAL-WITH-FACE")).decode() not in mine.data.decode()


@pytest.mark.parametrize("text", ["not json", '{"version": 2, "items": []}', '{"version": 1, "items": [{"name": 1}]}'])
def test_an_unreadable_list_of_pictures_to_erase_stops_the_export(project, text):
    project.local.mkdir(exist_ok=True)
    (project.local / assets.RETIRED).write_text(text, encoding="utf-8")
    with pytest.raises(wiki_share.ShareError):
        built(project, "본문\n")


def test_an_uploaded_document_is_left_out_and_said(project):
    name = assets.store_doc(project, b"<html><body><script>x</script>HOSTILEDOC</body></html>")["name"]
    made = built(project, f"![보고서](../assets/{name})\n\n글 안의 [문서](../assets/{name}) 링크\n\n"
                          f"| a |\n|---|\n| ![b](../assets/{name}) |\n")
    safe(made.data)
    text = made.data.decode()
    assert "HOSTILEDOC" not in text and name not in text and base64.b64encode(b"<html>")[:6].decode() not in text
    assert text.count(wiki_share.DOC_LINE) == 3 and made.report["documents"] == 3


def test_exif_is_warned_about_and_left_as_it_is(project):
    plain = jpg()
    tagged = plain[:2] + b"\xff\xe1\x00\x10Exif\x00\x00GPSGPSGP" + plain[2:]
    first, second = stored(project, tagged), stored(project, plain)
    made = built(project, f"![a](../assets/{first}) ![a](../assets/{first}) ![b](../assets/{second})\n")
    assert made.report["exif"] == 1 and base64.b64encode(tagged).decode() in made.data.decode()
    assert not wiki_share.has_metadata(plain, "jpg") and not wiki_share.has_metadata(png(), "png")
    for broken in (b"", b"\xff\xd8\xff", b"\xff\xd8\xff\xe1\x00\x00", b"RIFF\x00\x00\x00\x00WEBPEXI"):
        assert wiki_share.has_metadata(broken, "jpg") is False


def test_the_size_cap_names_the_large_pictures(project, monkeypatch):
    name = stored(project, png(extra=b"x" * 3000))
    monkeypatch.setattr(wiki_share, "MAX_PICTURES", 12000)
    with pytest.raises(wiki_share.ShareError) as refused:
        built(project, f"![큰그림](../assets/{name})\n" * 50)  # one picture, many times
    assert refused.value.status == 413 and "큰그림" in str(refused.value)
    monkeypatch.setattr(wiki_share, "MAX_FILE", 1000)
    with pytest.raises(wiki_share.ShareError):
        built(project, "본문\n")
    monkeypatch.undo()
    monkeypatch.setattr(wiki_share, "LARGE_FILE", 100)
    assert built(project, "본문\n").report["large"]


def test_only_a_listed_page_is_read(project):
    write(project, "노트/매출.md", "본문\n")
    for path in ("../local/x", "노트/없음", "/etc/passwd", "노트/../노트/매출", ".trash/x"):
        with pytest.raises(wiki.NotFound):
            wiki_share.build(project, path)


def test_korean_file_names(project):
    made = built(project, "본문\n", head="---\ntitle: '3분기 매출 / 환불 <기준>: 정리'\n---\n")
    assert made.name == "3분기_매출_환불_기준_정리.html"


# --- the routes ---------------------------------------------------------------------------------

def post(c, path="노트/매출.md"):
    return c.post(SHARE + "/build", json={"path": path}, headers={"Origin": BASE})


def test_preview_and_download_are_the_same_bytes(project):
    write(project, "노트/매출.md", "본문 **굵게**\n")
    with client(project) as c:
        made = post(c).json()
        assert made["name"] == "매출_정의.html" and re.fullmatch(r"b[0-9a-f]{10}", made["build"])
        address = f"{SHARE}/builds/{made['build']}"
        write(project, "노트/매출.md", "바뀐 글\n")  # the file is the one that was previewed
        seen, got = c.get(address), c.get(address + "/file")
        assert seen.status_code == got.status_code == 200 and seen.content == got.content
        assert "<strong>굵게</strong>" in seen.text and len(seen.content) == made["report"]["bytes"]
        assert c.head(address).status_code == 200
        assert seen.headers["content-type"].startswith("text/html")
        for name, value in assets.DOC_HEADERS.items():
            assert seen.headers[name.lower()] == value, name
        assert "sandbox" in seen.headers["content-security-policy"]
        assert got.headers["content-type"] == "application/octet-stream"
        assert got.headers["content-disposition"] == (
            "attachment; filename*=UTF-8''%EB%A7%A4%EC%B6%9C_%EC%A0%95%EC%9D%98.html")
        assert got.headers["content-security-policy"] == "default-src 'none'; sandbox"
        assert got.headers["x-content-type-options"] == "nosniff" and got.headers["cache-control"] == "no-store"


def test_the_routes_are_guarded(project, monkeypatch):
    write(project, "노트/매출.md", "본문\n")
    with client(project) as c:
        assert c.post(SHARE + "/build", json={"path": "노트/매출.md"},
                      headers={"Origin": "http://evil.example"}).status_code == 403
        assert c.post(SHARE + "/build", content=b"path=x", headers={"Origin": BASE}).status_code == 415
        assert post(c, "노트/없음.md").status_code == 404
        assert post(c, "../../x").status_code == 404
        assert c.post(SHARE + "/build", json={}, headers={"Origin": BASE}).status_code == 400
        made = post(c).json()
        address = f"{SHARE}/builds/{made['build']}"
        for wrong in (SHARE + "/builds/b0000000000", SHARE + "/builds/nothing", address.replace("shop", "none")):
            reply = c.get(wrong)
            assert reply.status_code == 404 and reply.headers["content-security-policy"] == web.HEADERS[
                "Content-Security-Policy"]
        c.cookies.clear()
        assert c.get(address).status_code == 401 and c.get(address + "/file").status_code == 401


def test_the_evidence_is_asked_for_by_the_dialog(project):
    write(project, "노트/매출.md", BUILT)
    with client(project) as c:
        left = post(c).json()
        asked = c.post(SHARE + "/build", json={"path": "노트/매출.md", "evidence": True}, headers={"Origin": BASE}).json()
        assert not left["report"]["evidence_in"] and asked["report"]["evidence_in"]
        assert "정책.md" not in c.get(f"{SHARE}/builds/{left['build']}/file").text
        seen, got = (c.get(f"{SHARE}/builds/{asked['build']}" + end) for end in ("", "/file"))
        assert "정책.md" in seen.text and seen.content == got.content
        assert c.post(SHARE + "/build", json={"path": "노트/매출.md", "evidence": "yes"},
                      headers={"Origin": BASE}).status_code == 400


def test_two_builds_are_kept_for_ten_minutes(project, monkeypatch):
    write(project, "노트/매출.md", "본문\n")
    clock = [1000.0]
    monkeypatch.setattr(web_share.time, "monotonic", lambda: clock[0])
    with client(project) as c:
        ids = [post(c).json()["build"] for _ in range(3)]
        assert [c.get(f"{SHARE}/builds/{b}").status_code for b in ids] == [404, 200, 200]
        clock[0] += web_share.SECONDS + 1
        assert c.get(f"{SHARE}/builds/{ids[2]}").status_code == 404
        assert c.get(f"{SHARE}/builds/{ids[2]}/file").json()["error"] == web_share.EXPIRED


def test_a_refusal_reaches_the_screen(project):
    write(project, "노트/매출.md", "본문\n", "---\nsources: [\n---\n")
    with client(project) as c:
        reply = post(c)
        assert reply.status_code == 409 and "문서 정보" in reply.json()["error"]


# --- md.py and the screen -----------------------------------------------------------------------

def test_inline_is_unchanged_unless_pictures_are_asked_for():
    text = "![a](x.png) [b](c.md) [![d](e.png)](https://t/) [f](g \"h\")"
    assert md.inline(text) == md.inline(text, images=False)
    assert all(set(run) == {"text", "bold", "italic", "code", "strike", "href"} for run in md.inline(text))
    runs = md.inline(text, images=True)
    assert [run["image"]["src"] for run in runs if "image" in run] == ["x.png", "e.png"]
    assert [run["local"]["url"] for run in runs if "local" in run] == ["c.md", "g"]
    assert md.blocks("3. a\n4. b")[0]["start"] == 3 and "start" not in md.blocks("1. a")[0]


def test_the_menu_and_the_dialog():
    wiki_js = (web.STATIC / "wiki.js").read_text(encoding="utf-8")
    share = (web.STATIC / "wikishare.js").read_text(encoding="utf-8")
    assert 'label: "공유…"' in wiki_js and wiki_js.index('"wk-menu-print"') < wiki_js.index('"wk-menu-share"')
    assert "await saveNow(edit)" in wiki_js.split("async function sharePage")[1].split("openShare")[0]
    assert 'sandbox: ""' in share and "allow-" not in share
    assert "파일을 내려받았습니다. 받은 사람은 askdb 없이 열 수 있습니다." in share
    assert '"근거(출처 파일 이름·인용)"' in share and "`${EVIDENCE} 넣기`" in share
    assert 'type: "checkbox", "data-key": "wk-share-evidence" }' in share  # not checked until the person ticks it
    assert "evidence: evidence.checked" in share and 'evidence.addEventListener("change", () => make())' in share


def test_a_snapshot_keeps_a_paragraphs_indent(project):
    write(project, "노트/들여.md", "　　들여쓴 문단\n")
    assert "　　들여쓴 문단" in wiki_share.build(project, "노트/들여.md").data.decode("utf-8")
