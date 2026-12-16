"""One conversation holding every kind of thing an answer can show (the parity fixture of the faithful
share, export and hand-off work, docs/release-notes-0.8.8.md).

`make(project)` writes it with the real stores and returns the conversation id. Every block kind is here:
a result table, a Markdown table, bar / line / donut charts, a ```diagram block, a Mermaid-subset block,
an SVG, a picture sent with the question, a code block, a KPI tile (a one-value result), a model-made web
app with a script, a calculator app and an app that reads the answer's table (window.ASKDB_DATA).
"""
from __future__ import annotations

import struct
import zlib

from askdb import chats  # noqa: I001 - chats first: chat_images and agent import each other
from askdb import chat_images

DIAGRAM = "제목: 주문 흐름\ncustomer: 고객\nserver: 주문 서버\nstock: 재고 DB @data\ncustomer -> server : 주문\nserver -> stock : 확인"
MERMAID = "flowchart LR\n  A[접수] --> B{재고?}\n  B -->|있음| C[출고]\n  B -->|없음| D[발주]"
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 60" role="img" aria-label="신호등">'
       '<rect x="2" y="2" width="116" height="56" rx="8" fill="#2d3142"/>'
       '<circle cx="30" cy="30" r="14" fill="#ec4647"/><circle cx="60" cy="30" r="14" fill="#f2a600"/>'
       '<circle cx="90" cy="30" r="14" fill="#00b894"/></svg>')
COUNTER = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>클릭 카운터</title>
<style>body{font-family:system-ui,sans-serif;margin:16px}button{font:inherit;padding:6px 12px}</style></head>
<body><h1>클릭 카운터</h1><p>누른 횟수: <output id="n">0</output></p>
<button type="button" id="b">누르기</button> <button type="button" onclick="document.getElementById('n').textContent='0'">처음으로</button>
<script>
var n = 0;
document.getElementById("b").addEventListener("click", function () { n++; document.getElementById("n").textContent = String(n); });
</script></body></html>"""
CALCULATOR = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>할인 계산기</title>
<style>body{font-family:system-ui,sans-serif;margin:16px;max-width:480px}label{display:block;margin:8px 0 4px}</style></head>
<body><h1>할인 계산기</h1>
<form id="f"><label for="p">가격(원)</label><input id="p" type="number" value="10000">
<label for="r">할인율(%)</label><input id="r" type="number" value="10"><button>계산</button></form>
<output id="out" aria-live="polite"></output>
<script>
function update() {
  var p = Number(document.getElementById("p").value) || 0, r = Number(document.getElementById("r").value) || 0;
  document.getElementById("out").textContent = "할인가: " + Math.round(p * (1 - r / 100)).toLocaleString("ko-KR") + "원";
}
document.getElementById("f").addEventListener("submit", function (e) { e.preventDefault(); update(); });
document.addEventListener("input", update);
update();
</script></body></html>"""
DATA_APP = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>표 요약 앱</title></head>
<body><h1>표 요약 앱</h1><p id="s">표가 들어오지 않았습니다. "답의 표를 앱에 넣기"를 켜세요.</p>
<script>
var d = window.ASKDB_DATA;
if (d && d.rows) { document.getElementById("s").textContent = "행 " + d.rows.length + "개 · 첫 행: " + d.rows[0].join(", "); }
</script></body></html>"""
CODE = "def total(rows):\n    return sum(r[1] for r in rows)\n"
TEXT = f"""## 결과 요약

지역별 매출을 정리했습니다.

| 지역 | 매출(원) |
|---|---:|
| 서울 | 1,200 |
| 부산 | 800 |

```diagram
{DIAGRAM}
```

```mermaid
{MERMAID}
```

```svg
{SVG}
```

```python
{CODE}```

```html
{COUNTER}
```

```html
{CALCULATOR}
```

```html
{DATA_APP}
```
"""
RESULT = {"columns": ["지역", "매출"], "rows": [["서울", 1200], ["부산", 800], ["대구", 650]], "truncated": False}
BAR = {"type": "bar", "title": "지역별 매출", "x": ["서울", "부산", "대구"], "series": [{"name": "매출", "values": [1200, 800, 650]}]}
LINE = {"type": "line", "title": "월별 추이", "x": ["1월", "2월", "3월", "4월"],
        "series": [{"name": "매출", "values": [100, 140, 120, 180]}, {"name": "비용", "values": [80, 90, 95, 100]}]}
DONUT = {"type": "donut", "title": "구성비", "x": ["가", "나", "다"], "series": [{"name": "비중", "values": [50, 30, 20]}]}
# Strings an outlet must never show as visible text outside a code toggle.
RAW = ("```", "flowchart LR", "customer -> server", '"series"', "addEventListener(\"click\"", "<circle cx")


def png(width: int = 8, height: int = 6) -> bytes:
    """A small real PNG (one colour), made here: nothing is read from disk."""
    row = b"\x00" + b"\x25\x7d\xe0" * width
    raw = zlib.compress(row * height)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def make(project, title: str = "모든 블록 <시험>") -> str:
    store = chats.ChatStore(project)
    node = store.create("chat", None, title)
    cid = node["id"]
    picture = chat_images.Picture("png", png(), 8, 6)
    images = chat_images.save(store, cid, [picture])
    store.append(cid, {"id": "e1", "question": "지역별 매출을 보여 주고 앱도 만들어 줘", "at": "2026-12-16T10:00:00",
                       "text": TEXT, "result": RESULT, "chart": BAR, "sql": "select 지역, sum(금액) from 매출 group by 1",
                       "images": images, "svgs": [0]})
    store.append(cid, {"id": "e2", "question": "월별 추이는?", "at": "2026-12-16T10:01:00", "text": "추이입니다.",
                       "result": {"columns": ["월", "매출", "비용"], "rows": [["1월", 100, 80], ["2월", 140, 90],
                                                                         ["3월", 120, 95], ["4월", 180, 100]]},
                       "chart": LINE})
    store.append(cid, {"id": "e3", "question": "구성비는?", "at": "2026-12-16T10:02:00", "text": "구성비입니다.",
                       "result": {"columns": ["항목", "비중"], "rows": [["가", 50], ["나", 30], ["다", 20]]},
                       "chart": DONUT})
    store.append(cid, {"id": "e4", "question": "총 매출은?", "at": "2026-12-16T10:03:00", "text": "총 매출입니다.",
                       "result": {"columns": ["총 매출"], "rows": [[2650]]}})
    return cid
