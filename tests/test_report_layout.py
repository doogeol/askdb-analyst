"""Stable, navigable report numbers in the chat, shared text and local exports."""
import io
import re
import xml.etree.ElementTree as ET
import zipfile

import pytest

from askdb import chat_share, chats, report_layout as layout, research, wiki_send
from test_research_web import API, c, fake, new_chat, project, send, until  # noqa: F401

BODY = """# 제목

> 작성 정보

## 서론

근거 [S2, S3]와 `[S5]` 입니다.

#### 소제목

##### 하위 항목

###### 끝

| 열 | 값 |
|---|---|
| S2 | 10 |

### 소제목

```mermaid
sequenceDiagram
A->>B: 요청
```

```text
## 번호 없음
[S4]
```

## 8. 요약

<script>bad</script>
"""


def test_skips_duplicate_labels_and_protected_code():
    enabled = layout.view(BODY)["items"]
    disabled = layout.view(BODY, False)["items"]
    assert [b["label"] for b in enabled] == [
        "1. 서론", "1.1 소제목", "1.1.1 하위 항목", "1.1.1.1 끝", "표 1 · 끝", "1.2 소제목", "그림 1 · 소제목", "2. 요약"]
    ids = [b["id"] for b in enabled]
    assert len(set(ids)) == len(ids) and ids == [b["id"] for b in disabled]
    text = layout.markdown(BODY)
    assert all(f'#{k})' in text and f'id="{k}"' in text for k in ids)
    assert "근거 [2][3]와 `[S5]`" in text and "| [2] | 10 |" in text and "## 번호 없음\n[S4]" in text
    assert "## 서론" in layout.markdown(BODY, False)
    assert "## 1. 2026 매출" in layout.markdown("## 2026 매출")


def test_html_and_docx_have_matching_destinations_and_real_tables():
    web = layout.export(BODY, fmt="html").decode()
    assert "<script>" not in web and "<table>" in web and "그림 목차" in web and "표 목차" in web
    assert re.findall('href="#(r[0-9a-f]+)"', web)
    assert set(re.findall('href="#(r[0-9a-f]+)"', web)) == set(re.findall('id="(r[0-9a-f]+)"', web))
    with zipfile.ZipFile(io.BytesIO(layout.export(BODY, fmt="docx"))) as doc:
        assert doc.testzip() is None
        for name in doc.namelist():
            ET.fromstring(doc.read(name))
        source = doc.read("word/document.xml").decode()
        assert '<w:tbl>' in source and "1.1.1 하위 항목" in source and "표 1" in source
        assert set(re.findall('w:anchor="(.*?)"', source)) == set(re.findall('w:name="(.*?)"', source))


def test_million_character_report_is_not_lost_or_renumbered_at_a_chunk_boundary():
    text = "# 조사\n" + "".join("## 절\n" + "글 " * 5000 + "\n" for _ in range(100))
    assert len(text) > 1_000_000
    marked = layout.markdown(text)
    assert marked.count("글 ") == 500_000 and "## 100. 절\n" in marked


@pytest.mark.parametrize("numbered", [True, False])
def test_default_and_option_apply_to_report_wiki_share_and_download(c, fake, project, numbered):
    cid = new_chat(c)
    assert c.get("/api/research/settings").json()["numbered"]
    assert send(c, "PUT", "/api/research/settings", {"numbered": numbered, "confirm_plan": False}).is_success
    made = send(c, "POST", f"{API}/research", {"chat": cid, "question": "환불 정책과 매출의 관계는?"}).json()
    rid = made["research"]["id"]
    assert until(c, rid, {"done", "failed"})["status"] == "done"
    entry = c.get(f"{API}/chats/{cid}").json()["entries"][-1]
    assert entry["report_layout"]["enabled"] is numbered
    assert "## 결론" in entry["text"] and "조사 범위" in entry["text"]
    expected = "1. 한눈에 보기" if numbered else "한눈에 보기"
    base = f"{API}/research/{rid}/report.md"
    assert "## " + expected in c.get(base).text
    assert c.get(base + "?format=docx").content[:2] == b"PK"
    assert expected in c.get(base + "?format=html").text
    assert c.get(base + "?format=bad").status_code == 400
    sent = send(c, "POST", f"{API}/research/{rid}/wiki").json()
    body = (project.wiki / sent["path"]).read_text(encoding="utf-8")
    assert "## " + expected in body and "[[#" + expected in body
    assert expected in chat_share.build(project, cid).data.decode()
    assert "## " + expected in chats.ChatStore(project).export_markdown(cid)
