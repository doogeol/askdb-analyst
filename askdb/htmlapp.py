"""A page a model wrote, run inside the chat (design chat web app).

An answer's ```html block is first shown dead (the strict preview route). A person's press of 실행
loads the same block from `/run`, a page served under its own policy: scripts may run, nothing may be
fetched, stored, opened or navigated to, and the frame has an opaque origin (`sandbox allow-scripts
allow-forms`, also sent as a CSP `sandbox`, so the page is sandboxed even outside the frame). A tiny
script put first (`BOOT`) only reports errors to the card, stops link clicks and form submissions
before they start and takes away WebRTC and history traversal. A navigation a script starts itself
(`location.href = ...`) cannot be stopped from inside an opaque origin (the Navigation API sends it no
events); it is refused by askdb's own page policy (`frame-src 'self'`), and the card then drops the frame. The rows of the answer go in only when the person ticked it, as a frozen
`window.ASKDB_DATA` written into the page by the server, masked as exports are: the frame never calls
back. Pure functions over text; the routes are in `web_htmlapp`.
"""
from __future__ import annotations

import json
import re

from . import md
from .ingest import redact

MAX_APP = 512 * 1024  # bytes of a page that may run (the card shows bigger ones as code only)
MAX_DATA = 256 * 1024  # bytes of the rows written into it
MAX_DATA_ROWS = 5000
LANGS = ("html", "htm", "xhtml")
# A fence without a language that is plainly a page counts as one (the model forgot the label).
BARE = re.compile(r"\s*(?:<!doctype\s+html|<html[\s>])", re.IGNORECASE)
DOCTYPE = re.compile(r"\s*(<!doctype[^>]*>)", re.IGNORECASE)
REFRESH = re.compile(r"<meta\b[^>]*http-equiv\s*=\s*[\"']?\s*refresh[^>]*>", re.IGNORECASE)
# A file the page names next to itself (style.css, app.js): what a split answer gave in its own fence.
LOCAL = r"""(?![a-z][a-z0-9+.-]*:|//)[^"'\s>]+"""
LINK_CSS = re.compile(r"""<link\b[^>]*\bhref\s*=\s*["']?""" + LOCAL + r"""\.css(?=["'\s>])[^>]*>""", re.IGNORECASE)
SCRIPT_JS = re.compile(r"""<script\b[^>]*\bsrc\s*=\s*["']?""" + LOCAL + r"""\.js(?=["'\s>])[^>]*>\s*</script\s*>""",
                       re.IGNORECASE)
RRN = re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[- ]?[1-8]\d{6}(?!\d)")  # as wiki_chat.RRN
HIDDEN = "(가린 값)"

# The policy of `/run`. Scripts and inline styles of the page itself; pictures, fonts and sound only
# from data: and blob: (what a script makes); no connection, form target, frame, worker, plugin or base.
# 'unsafe-eval' gives nothing the page's own inline script does not already have (and calculators use it).
RUN_POLICY = ("default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
              "img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; "
              "form-action 'none'; frame-src 'none'; child-src 'none'; worker-src 'none'; manifest-src 'none'; "
              "object-src 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox allow-scripts allow-forms")
RUN_HEADERS = {
    "Content-Security-Policy": RUN_POLICY,
    "X-Frame-Options": "SAMEORIGIN",
    "X-DNS-Prefetch-Control": "off",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), hid=(), "
                          "bluetooth=(), midi=(), display-capture=(), clipboard-read=(), fullscreen=(), "
                          "publickey-credentials-get=(), screen-wake-lock=(), xr-spatial-tracking=()",
}
# The same walls for the file a person downloads and opens on the PC, where no frame holds it.
FILE_POLICY = ("default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
               "img-src data: blob:; font-src data:; media-src data: blob:; form-action 'none'; base-uri 'none'")

# Put before anything of the page. It holds its own copies of what it calls, so that the page cannot
# change them under it; the messages it sends are only words for the card's error list.
BOOT = r"""(function(){"use strict";
var W=window,P=W.parent,A=Reflect.apply,post=P.postMessage,pd=Event.prototype.preventDefault,S=String,n=0,D=Object.defineProperty;
function send(k,t){if(k!=="tick"){if(n>=50)return;n++;}try{A(post,P,[{askdbApp:1,kind:k,text:S(t).slice(0,300)},"*"]);}catch(e){}}
W.addEventListener("error",function(e){if(e.message)send("error",e.message+(e.lineno?" ("+e.lineno+"행)":""));},true);
W.addEventListener("unhandledrejection",function(e){var r=e.reason;send("error","처리되지 않은 Promise: "+(r&&r.message||r));});
document.addEventListener("securitypolicyviolation",function(e){send("blocked","차단됨: "+e.effectiveDirective+(e.blockedURI?" "+S(e.blockedURI).slice(0,80):""));});
W.addEventListener("submit",function(e){A(pd,e,[]);},true);
try{D(HTMLFormElement.prototype,"submit",{value:function(){send("blocked","폼 전송은 막혀 있습니다.");},writable:false,configurable:false});}catch(e){}
W.addEventListener("click",function(e){var a=e.target&&e.target.closest&&e.target.closest("a[href]");
if(a&&S(a.getAttribute("href")).charAt(0)!=="#"){A(pd,e,[]);send("blocked","링크는 열 수 없습니다.");}},true);
["back","forward","go"].forEach(function(k){try{D(History.prototype,k,{value:function(){},writable:false,configurable:false});}catch(e){}});
["RTCPeerConnection","webkitRTCPeerConnection","RTCDataChannel","RTCIceTransport"].forEach(function(k){try{D(W,k,{value:undefined,writable:false,configurable:false});}catch(e){}});
setInterval(function(){send("tick","");},1000);
})();"""
DATA = ('<script>Object.defineProperty(window,"ASKDB_DATA",{{enumerable:true,value:(function f(v){{'
        'if(v&&typeof v==="object"){{Object.freeze(v);for(var k in v)f(v[k]);}}return v;}})({data})}});</script>')
HEAD = '<meta charset="utf-8"><script>' + BOOT + "</script>"
VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1">'


def is_page(lang: str, body: str) -> bool:
    return lang in LANGS or (lang == "" and bool(BARE.match(body)))


def pages(text: str) -> list[str]:
    """The top-level page blocks of an answer, in order: the n of `.../html/{n}` (markdown.js counts the same)."""
    return [body for lang, body, _ in md.fences(text) if is_page(lang, body)]


def source(text: str, number: int) -> str | None:
    """Page `number` of an answer as it is shown and run. An answer with one page whose CSS or script
    the model put in a fence of its own (the page naming `style.css`, `app.js`), and exactly one such
    fence of each kind, gets them back in place; anything less plain is left as written."""
    found = md.fences(text)
    blocks = [body for lang, body, _ in found if is_page(lang, body)]
    if not 0 <= number < len(blocks):
        return None
    page = blocks[number]
    if len(blocks) == 1:
        css = [body for lang, body, _ in found if lang == "css"]
        js = [body for lang, body, _ in found if lang in ("js", "javascript")]
        if len(css) == 1 and len(LINK_CSS.findall(page)) == 1:
            style = re.sub(r"</(style)", r"<\\/\1", css[0], flags=re.IGNORECASE)
            page = LINK_CSS.sub(lambda _: f"<style>\n{style}\n</style>", page)
        if len(js) == 1 and len(SCRIPT_JS.findall(page)) == 1:
            script = re.sub(r"</(script)", r"<\\/\1", js[0], flags=re.IGNORECASE)
            page = SCRIPT_JS.sub(lambda _: f"<script>\n{script}\n</script>", page)
    return page


def _with_head(page: str, head: str) -> str:
    """`head` put first: after the doctype if there is one; a fragment gets a page around it."""
    found = DOCTYPE.match(page)
    if found:
        return found[1] + head + page[found.end():]
    if BARE.match(page):
        return "<!doctype html>" + head + page
    return f'<!doctype html><html lang="ko"><head>{head}{VIEWPORT}</head><body>' + page


# Elements that start a load or a navigation on their own, refused by the policy but only after the browser
# has already opened a connection to the host they name: renamed, so that they are never tried.
FRAMES = re.compile(r"<(/?)(iframe|frame|frameset|object|embed|portal|fencedframe)(?=[\s/>])", re.IGNORECASE)


def defused(page: str) -> str:
    """The page without its meta refresh and with its frames and plugins renamed to inert elements."""
    return FRAMES.sub(lambda m: f"<{m[1]}askdb-blocked-{m[2].lower()}", REFRESH.sub("", page))


def run_page(page: str, data: dict | None = None) -> bytes:
    """The page that runs: the boot script first, then the rows if given, then the page `defused`."""
    head = HEAD
    if data is not None:
        blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
        blob = blob.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        head += DATA.format(data=blob)
    return _with_head(defused(page), head).encode("utf-8", "replace")


def file_page(page: str) -> bytes:
    """The page as downloaded: as written, with a policy that keeps it off the network on the PC too."""
    meta = f'<meta http-equiv="Content-Security-Policy" content="{FILE_POLICY}">'
    return _with_head(page, '<meta charset="utf-8">' + meta).encode("utf-8", "replace")


def masked(text: str) -> str:
    return RRN.sub(HIDDEN, redact(text)[0])


def _clean(value, depth: int = 0):
    if isinstance(value, str):
        return masked(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (list, tuple)) and depth < 6:
        return [_clean(v, depth + 1) for v in value[:MAX_DATA_ROWS]]
    if isinstance(value, dict) and depth < 6:
        return {masked(str(k)): _clean(v, depth + 1) for k, v in list(value.items())[:200]}
    return masked(str(value))


def data_of(entry: dict) -> dict | None:
    """The rows behind an answer as an app gets them, None when it has none: secrets masked as in
    exports, at most MAX_DATA_ROWS rows and MAX_DATA bytes (`truncated` says when rows were left out)."""
    result = entry.get("result")
    if not (isinstance(result, dict) and isinstance(result.get("columns"), list) and result["columns"]):
        return None
    columns = [masked(str(c)) for c in result["columns"]]
    rows, size, truncated = [], 0, bool(result.get("truncated"))
    for row in result.get("rows") or []:
        cells = _clean(list(row) if isinstance(row, (list, tuple)) else [row])
        size += len(json.dumps(cells, ensure_ascii=False, default=str).encode()) + 1
        if len(rows) >= MAX_DATA_ROWS or size > MAX_DATA:
            truncated = True
            break
        rows.append(cells)
    data = {"question": masked(str(entry.get("question") or ""))[:300], "columns": columns, "rows": rows,
            "truncated": truncated}
    chart = entry.get("chart")
    if isinstance(chart, dict) and len(json.dumps(chart, default=str)) <= MAX_DATA // 4:
        data["chart"] = _clean(chart)
    return data


def wiki_body(page: str) -> str:
    """The body of a wiki note holding the page as code: the wiki never runs it."""
    longest = max((len(run) for run in re.findall(r"`+", page)), default=0)
    fence = "`" * max(3, longest + 1)
    return (f"대화에서 만든 HTML 앱입니다. 위키에서는 코드로만 보입니다.\n\n{fence}html\n{masked(page).rstrip()}\n{fence}")


# --- what the model is told when the question asks for an app -----------------------------------

ASKED = re.compile(r"웹\s?앱|앱으로|앱을?\s?만들|앱\s?만들|계산기|시뮬레이터|대시보드\s?(?:를\s?)?만들|html\s?(?:로|으로)|"
                   r"실행(?:되는|할\s?수|가능|해\s?볼)|인터랙티브|web\s?app|interactive|calculator|simulator", re.IGNORECASE)
RULE = """[웹 앱] 사용자가 채팅 안에서 실행되는 앱(웹 앱·계산기·시뮬레이터·대시보드 등)을 요청했다. 이번 답에서는 앞의 "HTML 은 인라인 CSS 만" 규칙 대신 이것을 따른다.
- answer 에 완결된 HTML 파일 하나를 ```html 블록 하나로 넣는다. CSS 는 <style>, 스크립트는 <script> 로 같은 파일 안에 쓴다(블록을 나누지 않는다).
- 외부 라이브러리·CDN·웹 폰트·이미지 주소·링크·fetch·XHR·WebSocket 은 쓰지 않는다. 앱은 네트워크가 없는 격리된 칸에서 돌아 아무것도 불러올 수 없다. 그림은 <canvas> 나 인라인 SVG 로 직접 그린다.
- localStorage·쿠키·새 창·alert/confirm/prompt·페이지 이동은 막혀 있다. 결과는 화면 안의 글자로 보여 준다. 버튼은 type="button" 과 click 처리로 만든다.
- 화면 글자는 한국어로, 휴대폰에서도 보이게(viewport meta, 가변 폭) 만들고, 입력에는 <label for> 을 붙이고 키보드로 쓸 수 있게 한다.
- 조회 결과 행이 필요하면 숫자를 옮겨 적지 말고, 사람이 카드에서 "답의 표를 앱에 넣기"를 켜면 window.ASKDB_DATA = {columns:[...], rows:[[...]], truncated} 로 들어온다고 보고 쓴다. 없을 때(undefined)는 그 안내 문구를 화면에 보여 준다.
- answer 끝에 앱이 하는 일과 못 하는 일(네트워크·저장 없음, 새로고침하면 입력이 사라짐)을 짧게 적고, 카드의 "실행"을 눌러야 동작한다고 알린다.
예:
```html
<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>할인 계산기</title>
<style>body{font-family:system-ui,sans-serif;margin:16px;max-width:480px}label{display:block;margin:10px 0 4px}
input{font:inherit;padding:6px;width:100%;box-sizing:border-box}output{display:block;margin-top:12px;font-weight:700}</style>
</head><body>
<h1>할인 계산기</h1>
<label for="price">가격(원)</label><input id="price" type="number" min="0" value="10000">
<label for="rate">할인율(%)</label><input id="rate" type="number" min="0" max="100" value="10">
<output id="out" aria-live="polite"></output>
<script>
const $ = (id) => document.getElementById(id);
function update() {
  const price = Number($("price").value) || 0, rate = Number($("rate").value) || 0;
  $("out").textContent = "할인가: " + Math.round(price * (1 - rate / 100)).toLocaleString("ko-KR") + "원";
}
document.addEventListener("input", update);
update();
</script>
</body></html>
```"""


def wanted(question: str) -> bool:
    return bool(ASKED.search(question))


def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the rule goes with a question that asks for an app, and with no other."""
    return ([RULE] if wanted(str(data.get("question") or "")) else []), None, {}
