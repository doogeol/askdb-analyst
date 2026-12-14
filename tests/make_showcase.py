"""Seed a project with the conversations the browser QA looks at (design §12, work order Q1).

    python tests/make_showcase.py <project folder>

The folder becomes an askdb project if it is not one yet. Stop the web server first: it is the
only writer of the conversation index. Each run adds another set. Not collected by pytest.
"""
from __future__ import annotations

import datetime as dt
import struct
import sys
import uuid
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from askdb.chats import STOPPED, ChatStore  # noqa: E402
from askdb.config import Project  # noqa: E402

FENCE = "```"


def fenced(lang: str, body: str, mark: str = FENCE) -> str:
    return f"{mark}{lang}\n{body.strip(chr(10))}\n{mark}"


def entry(question: str, text: str = "", **fields) -> dict:
    return {"id": uuid.uuid4().hex[:8], "question": question,
            "at": dt.datetime.now().isoformat(timespec="seconds"), "text": text,
            "assumptions": [], "clarification": None, "sql": None, "result": None, "chart": None,
            "queries": [], "tokens": {"in": 0, "out": 0}, "artifact": None, "error": None,
            "backend": "OpenCode", "model": "corp/llm-a", "seconds": 72.4, "digest": text[:200] or None,
            "sources": [], **fields}


REGIONS = ["서울", "경기", "부산", "대구", "인천", "광주", "대전", "울산"]
SALES = [128_400_000, 96_300_500, 55_120_000, 31_000_000, 42_750_000, 18_900_000, 21_300_000, 15_050_000]
RESULT = {"columns": ["지역", "매출", "주문수", "환불률"],
          "rows": [[r, s, s // 41_000, round(1.2 + i * .35, 2)] for i, (r, s) in enumerate(zip(REGIONS, SALES))],
          "truncated": False}
CHART = {"type": "bar", "title": "지역별 매출", "x": REGIONS, "series": [{"name": "매출", "values": SALES}]}
MONTHS = [f"2026-{m:02d}" for m in range(1, 12)]
LINES = {"type": "line", "title": "월별 매출과 목표", "x": MONTHS,
         "series": [{"name": "매출", "values": [70 + (i * 13) % 31 for i in range(11)]},
                    {"name": "목표", "values": [80 + i for i in range(11)]}]}
LONG = {"columns": ["번호", "고객", "금액", "메모"],
        "rows": [[i, f"고객 {i:02d}", 12_345 * i,
                  None if i % 7 == 0 else "아주 긴 메모는 표 안에서 줄을 바꿔야 합니다 " * (3 if i % 9 == 0 else 1)]
                 for i in range(1, 61)],
        "truncated": False}
SQL = """SELECT region AS 지역, sum(amount) AS 매출, count(*) AS 주문수  -- 지난달
FROM shop.orders
WHERE ordered_at >= date_trunc('month', current_date) - INTERVAL 1 MONTH
GROUP BY ALL
ORDER BY 매출 DESC;"""

CODE = {
    "sql": SQL,
    "python": '''import csv
from pathlib import Path

@staticmethod
def total(path: Path, column: str = "amount") -> float:
    """합계를 구한다."""
    with open(path, encoding="utf-8") as file:
        return sum(float(row[column] or 0) for row in csv.DictReader(file))  # 빈 값은 0
''',
    "javascript": '''// 합계
const total = (rows) => rows.reduce((sum, { amount = 0 }) => sum + amount, 0);
console.log(`합계 ${total([{ amount: 1_000 }])}`, /\\d+/g.test("12"));
''',
    "typescript": '''interface Order { id: number; amount: number | null }
export async function load(url: string): Promise<Order[]> {
  const reply = await fetch(url);
  return (await reply.json()) as Order[];
}''',
    "json": '''{"region": "서울", "amount": 128400000, "ok": true, "tags": [null, -1.5e3]}''',
    "xml": '''<!-- 설정 -->
<report title="매출" lang="ko">
  <chart type="bar" series="1"/>
</report>''',
    "css": '''/* 카드 */
.card > h2:hover { --gap: 8px; margin: 0 auto var(--gap); color: #1D4ED8 !important; }
@media (max-width: 480px) { .card { display: none; } }''',
    "bash": '''#!/bin/sh
for f in "$HOME"/data/*.csv; do
  echo "${f##*/}: $(wc -l < "$f")"  # 줄 수
done
askdb sync ./shop --no-pull''',
    "java": '''public final class Total {
    @Override
    public String toString() {
        long sum = java.util.stream.LongStream.of(1, 2, 3).sum(); // 6
        return "합계 " + sum;
    }
}''',
}

MARKDOWN = "\n\n".join([
    "# 제목 1: Markdown 전체 모음",
    "문단의 한 줄 바꿈은\n그대로 줄 바꿈입니다. **굵게**, *기울임*, __굵게__, _기울임_, ~~취소선~~, `inline code`, "
    "snake_case_name 은 그대로입니다. \\*별표\\* 는 이스케이프합니다.",
    "## 제목 2: 링크와 이미지",
    "[설명이 있는 링크](https://example.com/report?q=1) · <https://example.com/angle> · https://example.com/bare · "
    "<mailto:team@example.com> · [허용하지 않는 주소](javascript:alert(1)) · ![외부 이미지](http://askdb.invalid/a.png)",
    "태그와 엔티티는 입력한 그대로 보입니다: <b>bold</b> <script>alert(1)</script> &amp; &lt;",
    "### 제목 3: 목록",
    "- 첫째 항목\n- 둘째 항목\n  - 안쪽 항목\n    1. 더 안쪽 번호\n    2. 두 번째\n- [ ] 할 일\n- [x] 끝낸 일",
    "3. 세 번째에서 시작\n4. 네 번째",
    "#### 제목 4: 인용과 구분선",
    "> 인용한 문단입니다.\n> 두 번째 줄.\n>\n> > 중첩 인용\n> - 인용 안의 목록",
    "---",
    "##### 다섯 단계 제목은 4단계로 보입니다",
    "| 왼쪽 | 가운데 | 오른쪽 | 숫자 열 | 긴 설명 |\n|:---|:---:|---:|---|---|\n"
    "| 서울 | `A` | 10 | 1,234,000원 | 이 칸은 서른두 글자를 넘겨서 줄이 바뀌어야 하는 긴 설명입니다 |\n"
    "| 부산 | **B** | 2,000 | 12.5% | 짧음 |\n| 대구 | [C](https://example.com) | -3 | - | a \\| b |",
    "## 코드",
    *(fenced(lang, body) for lang, body in CODE.items()),
    fenced("", "언어가 없는 블록\n    들여쓰기 유지", "~~~"),
    fenced("text", "\n".join(f"{i:02d} 24줄이 넘는 블록은 펼치기가 있습니다 " + "가로로 긴 줄 " * (6 if i == 3 else 0)
                             for i in range(1, 41))),
])

PAGE = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="1;url=http://askdb.invalid/refreshed">
<style>
  body { margin: 0; padding: 24px; font-family: system-ui, sans-serif; background: #f5f6f8; color: #14171c; }
  .cards { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
  .card { background: #fff; border: 1px solid #e2e5ea; border-radius: 8px; padding: 16px; }
  .card b { display: block; font-size: 24px; color: #1d4ed8; }
</style>
</head>
<body>
  <h1>지난달 요약</h1>
  <div class="cards">
    <div class="card">매출<b>4.1억</b></div>
    <div class="card">주문<b>9,980</b></div>
    <div class="card" style="border-color:#1d4ed8">환불률<b>1.9%</b></div>
  </div>
  <p id="probe">스크립트는 실행되지 않았습니다.</p>
  <script>document.getElementById("probe").textContent = "실패: 스크립트가 실행되었습니다";</script>
  <p>외부 이미지: <img src="http://askdb.invalid/blocked.png" alt="(불러오지 않음)" width="120" height="40"></p>
  <p><a href="http://askdb.invalid/clicked">눌러도 이동하지 않는 링크</a></p>
</body>
</html>"""

HTML = "\n\n".join([
    "요청하신 페이지입니다. 첫 번째는 완결된 문서이고 두 번째는 조각입니다.",
    fenced("html", PAGE),
    fenced("html", '<h2 style="color:#0b6b2a">조각</h2>\n<p>doctype 없이 감싸서 보여 줍니다.</p>'),
])

SLIDES = "\n\n".join([
    "발표 자료를 만들었습니다.",
    fenced("slides", """# 11월 매출 보고
영업팀 · 2026년 12월

---

# 핵심 요약
- 매출 **4.1억 원**, 전월 대비 *+8%*
- 서울과 경기가 55%
  - 서울 `1.28억`
    - 강남권이 대부분
- 환불률은 [기준](https://example.com) 안

---

# 지역별 차트
{{chart}}

---

# 지역별 표
{{table}}

---

# 다음 달 할 일
1. 부산 재고 확인
2. 환불 원인 분류
3. 목표 다시 계산
4. 광고 예산 조정
5. 신규 지점 검토
6. 가격표 정리
7. 일곱 번째 항목
8. 여덟 번째 항목은 다음 장으로 넘어갑니다

---

# 쿼리
""" + fenced("sql", SQL), FENCE + "`"),
])

SOURCES = [{"source": "docs", "path": f"policy/refund-{i}.md", "lines": f"{i * 10}-{i * 10 + 12}"}
           for i in range(1, 8)]

SHOWCASE = [
    entry("Markdown 구성 요소와 언어별 코드를 모두 보여줘", MARKDOWN),
    entry("지난달 요약을 HTML 화면으로 만들어줘", HTML),
    entry("지난달 지역별 매출을 발표 자료로 만들어줘", SLIDES, result=RESULT, chart=CHART, sql=SQL,
          queries=[SQL, "SELECT count(*) FROM shop.orders"], tokens={"in": 18_230, "out": 2_104}),
    entry("지난달 지역별 매출을 표로 보여줘", "## 요약\n- 서울이 가장 큽니다.\n- 대전과 울산은 작습니다.",
          result=RESULT, chart=CHART, sql=SQL, queries=[SQL], assumptions=["지난달은 2026년 11월입니다.", "환불은 뺐습니다."],
          sources=SOURCES),
    entry("월별 매출을 목표와 비교해줘", "목표를 넘긴 달은 많지 않습니다.", chart=LINES, sql=SQL, queries=[SQL]),
    entry("고객 목록 60건을 보여줘", "전체 목록입니다.", result=LONG, sql="SELECT * FROM shop.customers LIMIT 60",
          queries=["SELECT * FROM shop.customers LIMIT 60"], seconds=8.0),
    entry("이번 달 주문은 몇 건이야?", "", result={"columns": ["주문 수"], "rows": [[9980]], "truncated": False},
          sql="SELECT count(*) AS \"주문 수\" FROM shop.orders", queries=["SELECT count(*) FROM shop.orders"], seconds=5.2),
    entry("매출 알려줘", "", clarification="총매출과 순매출 중 어느 쪽을 말씀하시나요?", digest="확인 질문"),
    entry("작년 매출도 비교해줘", error="AI 서비스에 연결할 수 없습니다. 네트워크를 확인하세요.", digest=None,
          queries=["SELECT max(ordered_at) FROM shop.orders"], seconds=14.0),
    entry("전체 로그를 전부 분석해줘", error="중지했습니다.", digest=None, seconds=33.0),
]

DIFF = """--- a/shop/total.py
+++ b/shop/total.py
@@ -1,9 +1,10 @@
 import csv
 from pathlib import Path
 
-def total(path: Path, column: str = "amount") -> float:
-    \"\"\"합계를 구한다.\"\"\"
-    with open(path) as file:
-        return sum(float(row[column]) for row in csv.DictReader(file))
+def total(path: Path, column: str = "net_amount") -> float:
+    \"\"\"환불을 뺀 합계를 구한다.\"\"\"
+    with open(path, encoding="utf-8") as file:
+        rows = csv.DictReader(file)
+        return sum(float(row[column] or 0) for row in rows)
 
 
 # 끝
@@ -20,3 +21,3 @@ def main():
     path = Path("orders.csv")
-    print(total(path))
+    print(f"{total(path):,.0f}")
     return 0"""

# Added to the showcase conversation: a diff fence, and references to files written inline.
SHOWCASE += [
    entry("합계 함수가 어떻게 바뀌었어?", "\n\n".join(["환불을 뺀 금액을 더하도록 바뀌었습니다.", fenced("diff", DIFF),
                                                 "머리글 없이 쓴 patch 블록입니다.",
                                                 fenced("patch", "-timeout = 30\n+timeout = 60\n retries = 3")])),
    entry("환불 기준이 어디에 적혀 있어?", "환불 기준은 `shop/policy.md:12-15` 에 있고, 예외는 `shop/policy.md:30` 을 보세요. "
          "전체 문서는 `shop/policy.md` 입니다. 없는 자료인 `nowhere/x.md:1` 은 글자로 남습니다."),
]


# --- addendum B: diff, photo, video and link cards; numbered evidence (design 0.7b §1.3, §4.2) -------

MEDIA_SOURCE, MEDIA_DIR = "showcase", "showcase-files"  # a folder source of the project, next to it
# The one VP8 key frame (1 x 1 pixel) a WebM of this script repeats.
VP8_FRAME = bytes.fromhex("3001009d012a01000100" + "0ec0fe25a400037000000000")


def make_png(width: int = 320, height: int = 200) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(b"\x00" + b"".join(bytes((x * 255 // width, y * 255 // height, 160)) for x in range(width))
                    for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def element(ident: int, payload: bytes) -> bytes:
    """One EBML element: its id, an 8-byte size, the payload."""
    code = ident.to_bytes((ident.bit_length() + 7) // 8, "big")
    return code + (0x0100000000000000 | len(payload)).to_bytes(8, "big") + payload


def make_webm(seconds: int = 2, fps: int = 10) -> bytes:
    """A container of 1 x 1 key frames shown at 320 x 180: about two seconds, one key frame per
    cluster, with cues, so it can be seeked. Written by hand (nothing is downloaded or installed);
    whether a browser plays it is checked in the scripted pass (QA-U 8)."""
    uint = lambda n: n.to_bytes(max(1, (n.bit_length() + 7) // 8), "big")
    head = element(0x1A45DFA3, b"".join(element(i, v) for i, v in (
        (0x4286, b"\x01"), (0x42F7, b"\x01"), (0x42F2, b"\x04"), (0x42F3, b"\x08"), (0x4282, b"webm"),
        (0x4287, b"\x02"), (0x4285, b"\x02"))))
    info = element(0x1549A966, element(0x2AD7B1, uint(1_000_000)) + element(0x4489, struct.pack(">d", seconds * 1000.0))
                   + element(0x4D80, b"askdb") + element(0x5741, b"askdb"))
    video = element(0xE0, element(0xB0, uint(1)) + element(0xBA, uint(1)) + element(0x54B0, uint(320))
                    + element(0x54BA, uint(180)))
    tracks = element(0x1654AE6B, element(0xAE, element(0xD7, b"\x01") + element(0x73C5, b"\x01")
                                         + element(0x83, b"\x01") + element(0x86, b"V_VP8") + video))
    clusters = []
    for i in range(seconds * fps):
        stamp = i * 1000 // fps
        block = element(0xA3, b"\x81" + stamp.to_bytes(2, "big") + b"\x80" + VP8_FRAME)
        clusters.append(element(0x1F43B675, element(0xE7, uint(stamp)) + block))
    # Cue positions count from the segment's data: info, tracks and the cues themselves come first.
    # Every position is written in 4 bytes, so the cues' length does not depend on them.
    def cues_at(first: int) -> bytes:
        points, at = [], first
        for i, cluster in enumerate(clusters):
            points.append(element(0xBB, element(0xB3, uint(i * 1000 // fps)) + element(
                0xB7, element(0xF7, b"\x01") + element(0xF1, at.to_bytes(4, "big")))))
            at += len(cluster)
        return element(0x1C53BB6B, b"".join(points))

    cue_data = cues_at(len(info) + len(tracks) + len(cues_at(0)))
    return head + element(0x18538067, info + tracks + cue_data + b"".join(clusters))


def media_files(root: Path) -> None:
    """The photo and the clip in a folder source of the project (S2's route finds them there; the
    `docs.media` rows come from a sync after S2 is in)."""
    folder = root / MEDIA_DIR
    (folder / "media").mkdir(parents=True, exist_ok=True)
    (folder / "media" / "photo.png").write_bytes(make_png())
    (folder / "media" / "clip.webm").write_bytes(make_webm())
    config = Project(root).load()
    if not any(item["name"] == MEDIA_SOURCE for item in config["sources"]):
        config["sources"].append({"name": MEDIA_SOURCE, "type": "folder", "path": str(folder)})
        Project(root).save(config)


def patch(path: str, text: str, **fields) -> dict:
    return {"path": path, "lang": path.rsplit(".", 1)[-1], "text": text, "truncated": False, "note": None, **fields}


def changed(path: str, added: int, deleted: int, status: str = "M", hidden: str | None = None) -> dict:
    return {"path": path, "status": status, "added": added, "deleted": deleted, "binary": False, "hidden": hidden}


PATCH = "@@ -1,4 +1,5 @@\n import csv\n-timeout = 30\n+timeout = 60\n+retries = 3\n \n def main():\n     return 0\n"
SIDE_A = {"kind": "file", "source": "shop", "path": "src/a.py"}
SIDE_B = {"kind": "file", "source": "shop", "path": "src/b.py"}
GIT_A = {"kind": "git", "source": "api-server", "rev": "main"}
GIT_B = {"kind": "git", "source": "api-server", "rev": "feature/login"}
TWO_FILES = {"kind": "diff", "by": "files", "title": "shop/src/a.py ↔ shop/src/b.py",
             "files": [changed("src/b.py", 2, 1)], "patches": [patch("src/b.py", PATCH)], "left": 0,
             "sides": {"a": SIDE_A, "b": SIDE_B}}
GIT_FILES = [changed(f"src/module{i:02d}.py", i + 1, i) for i in range(1, 14)] + [
    changed(".env", 1, 0, "A", "비밀값 파일")]
GIT_DIFF = {"kind": "diff", "by": "git", "title": "api-server: main → feature/login", "files": GIT_FILES,
            "patches": [patch(f["path"], PATCH) for f in GIT_FILES[:10]], "left": 4,
            "sides": {"a": GIT_A, "b": GIT_B}}
UNKNOWN = {"kind": "error", "line": "git: api-server main -> feature/logn",
           "message": "브랜치 ‘feature/logn’를 찾지 못했습니다. 있는 브랜치: main, dev, feature/login"}
IMAGE = {"kind": "image", "source": MEDIA_SOURCE, "path": "media/photo.png", "bytes": 0}
VIDEO = {"kind": "video", "source": MEDIA_SOURCE, "path": "media/clip.webm", "bytes": 0}
CORP = "https://wiki.corp.example/space/page?id=12"
LINK = {"kind": "link", "url": CORP, "host": "wiki.corp.example", "known": "question"}
LINK_UNKNOWN = {"kind": "link", "url": "https://docs.corp.example/guide/start", "host": "docs.corp.example",
                "known": None}
LINK_SOURCE = {"kind": "link", "url": "http://wiki/home", "host": "wiki", "known": "source"}
LINK_IP = {"kind": "link", "url": "http://10.0.0.5:8080/x", "host": "10.0.0.5", "known": "question"}


def group(*items, guessed: bool = False) -> dict:
    return {"guessed": guessed, "items": list(items)}


def show(*lines: str) -> str:
    return fenced("show", "\n".join(lines))


EVIDENCE = [
    {"n": 1, "kind": "doc", "source": "shop", "path": "policy.md", "lines": "12-15",
     "text": "환불은 구매 후 7일 이내에만 가능합니다.\n개봉한 식품은 환불하지 않습니다.\n배송비는 고객이 부담합니다."},
    {"n": 2, "kind": "doc", "source": "wiki", "path": "환불 정책", "lines": None, "text": "환불 요청은 고객센터에서 접수합니다."},
    {"n": 3, "kind": "doc", "source": "shop", "path": "faq.md", "lines": "3-6", "text": "교환은 14일 이내입니다."},
    {"n": 4, "kind": "sql"},
]
CITED_RESULT = {"columns": ["month", "revenue", "orders", "refunds", "net", "region"],
                "rows": [[f"2026-{m:02d}", 1000 * m, 10 * m, m, 900 * m, "서울"] for m in range(1, 13)],
                "truncated": False}
REF_ITEM = {"n": 5, "kind": "ref", "source": "shop", "path": "policy.md", "lines": "30-31",
            "text": "예외: 사전 협의한 대량 주문."}

SHOWCASE_B = [
    entry("a.py 와 b.py diff 해줘", "\n\n".join(["두 파일의 차이입니다.", show("diff: shop/src/a.py -> shop/src/b.py"),
                                              "타임아웃이 늘고 재시도가 생겼습니다."]), shows=[group(TWO_FILES)]),
    entry("api-server main이랑 feature/login 차이 보여줘",
          "\n\n".join(["파일 14개가 달라졌습니다.", show("git: api-server main -> feature/login")]),
          shows=[group(GIT_DIFF)]),
    entry("api-server main이랑 feature/logn 차이", "\n\n".join(["비교 결과입니다.", show(
        "git: api-server main -> feature/logn"), "나머지 설명은 그대로 보입니다."]), shows=[group(UNKNOWN)]),
    entry("이 변경을 diff 로 적어줘", "모델이 직접 적은 diff 입니다.\n\n" + fenced("diff", DIFF)),
    entry("첨부한 두 파일 diff 해줘", "질문에서 찾은 대상을 비교했습니다.", shows=[group(TWO_FILES, guessed=True)],
          attachments=["attachments/a.py", "attachments/b.py"]),
    entry("사진 보여줘", "\n\n".join(["사진입니다.", show(f"file: {MEDIA_SOURCE}/media/photo.png")]),
          shows=[group(IMAGE)]),
    entry("영상 틀어줘", "\n\n".join(["영상입니다.", show(f"file: {MEDIA_SOURCE}/media/clip.webm")]),
          shows=[group(VIDEO)]),
    entry("0.7.0 때 받은 show 답변", "\n\n".join(["그때는 show 블록이 글자로만 남습니다.", show("diff: shop/src/a.py -> shop/src/b.py")])),
    entry(f"{CORP} 열어줘", "\n\n".join(["링크입니다.", show(f"link: {CORP}")]), shows=[group(LINK)]),
    entry("문서 주소 알려줘", "\n\n".join(["모델이 적은 주소입니다.", show("link: https://docs.corp.example/guide/start")]),
          shows=[group(LINK_UNKNOWN)]),
    entry("링크 넷과 영상 하나", "\n\n".join(["여러 개를 한 번에 보여 드립니다.", show(
        f"link: {CORP}", "link: https://docs.corp.example/guide/start", "link: http://wiki/home",
        "link: http://10.0.0.5:8080/x", f"file: {MEDIA_SOURCE}/media/clip.webm")]),
          shows=[group(LINK, LINK_UNKNOWN, LINK_SOURCE, LINK_IP, VIDEO)]),
    entry("환불 기준이 뭐야? (번호 표시)", "환불은 7일 이내에만 됩니다 [1]. 위키에도 같은 내용이 있고 접수는 고객센터입니다 [1, 2]. "
          "범위를 벗어난 번호는 지워집니다 [7]. 영문자 뒤 a[1] 와 코드 `x[1]` 은 글자로 남습니다. 조회 결과는 [4] 입니다.",
          evidence=EVIDENCE, result=CITED_RESULT, sql=SQL, queries=[SQL]),
    entry("교환 기준은? (번호 없음)", "교환은 14일 이내에 가능합니다.", evidence=EVIDENCE[:3]),
    entry("정책 파일의 예외는?", "예외는 `shop/policy.md:30-31` 에 있습니다 [5].", evidence=EVIDENCE[:3] + [REF_ITEM]),
    entry("이번 달 주문 수", "9,980건입니다.", evidence=[], result={"columns": ["주문 수"], "rows": [[9980]],
                                                                 "truncated": False}, sql=SQL, queries=[SQL]),
    entry("지난 버전의 답변", "환불은 7일 이내입니다 [1].", sources=SOURCES[:2]),
]
SHOWCASE += SHOWCASE_B


def tab_states(store: ChatStore) -> list[tuple[str, str]]:
    """Eight conversations in the states a tab can show without a running server (§1.2)."""
    folder = store.create("folder", None, "탭 상태")["id"]

    def answered(question: str) -> dict:
        return entry(question, f"{question}: 답입니다.")

    def failed(question: str) -> dict:
        return entry(question, error="AI 서비스에 연결할 수 없습니다.", digest=None)

    def stopped(question: str) -> dict:
        return entry(question, error=STOPPED, digest=None)

    made = []
    for title, entries, seen in [
            ("읽음 (idle)", [answered("읽은 답")], 1),
            ("읽음 두 번 (idle)", [answered("첫 질문"), answered("둘째 질문")], 2),
            ("새 답", [answered("아직 안 본 답")], 0),
            ("본 뒤의 새 답", [answered("본 답"), answered("새로 온 답")], 1),
            ("실패", [failed("실패한 질문")], 0),
            ("본 뒤의 실패", [answered("본 답"), failed("그 뒤에 실패")], 1),
            ("중지 (idle, 표시 없음)", [answered("본 답"), stopped("중지한 질문")], 1),
            ("빈 대화 (idle)", [], 0)]:
        cid = store.create("chat", folder, f"탭: {title}")["id"]
        for at, item in enumerate(entries, 1):
            store.append(cid, item)
            if at == seen:
                store.mark_seen(cid, seen)
        made.append((title, cid))
    return made


def seed(root: Path) -> tuple[str, list[tuple[str, str]]]:
    """The showcase conversation, and (state, id) of those for the tab states."""
    project = Project(root)
    if not project.config_path.exists():
        project.init()
    media_files(root)
    store = ChatStore(project)

    def chat(title: str, parent: str | None, entries: list[dict], pinned: bool = False) -> str:
        cid = store.create("chat", parent, title)["id"]
        for item in entries:
            store.append(cid, item)
        store.mark_seen(cid, len(entries))  # looked at: only the tab states below are marked
        if pinned:
            store.update(cid, pinned=True)
        return cid

    report = store.create("folder", None, "분기 보고")["id"]
    quarter = store.create("folder", report, "2026 Q4")["id"]
    trials = store.create("folder", None, "실험")["id"]
    store.create("folder", trials, "빈 폴더")
    chat("월별 매출 추이", quarter, [entry("월별 매출 추이를 보여줘", "추이입니다.", chart=LINES)])
    chat("환불 원인", report, [entry("환불이 많은 이유는?", "- 배송 지연\n- 파손", sources=SOURCES[:2])])
    chat("재고 회전", trials, [entry("재고 회전율을 알려줘", "회전율은 **4.2** 입니다.")])
    chat("주간 점검", None, [entry("이번 주 점검 항목", "- [ ] 동기화\n- [x] 기준 확인")], pinned=True)
    chat("제목이 아주 긴 대화는 탐색기와 상단 경로에서 말줄임표로 줄여서 보여야 합니다", quarter, [])
    folder = store.create("folder", None, "쇼케이스")["id"]
    showcase = chat("화면 요소 모음", folder, SHOWCASE)
    return showcase, tab_states(store)


def main(argv: list[str]) -> None:
    if len(argv) != 1:
        raise SystemExit("usage: python tests/make_showcase.py <project folder>")
    root = Path(argv[0]).expanduser().resolve()
    cid, states = seed(root)
    print(f"{root}\n#/{root.name}/ask/{cid}")
    for title, each in states:
        print(f"#/{root.name}/ask/{each}  {title}")


if __name__ == "__main__":
    main(sys.argv[1:])
