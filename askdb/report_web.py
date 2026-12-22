"""Standalone, print-friendly documents. Content and links pass through the app's Markdown renderer."""
from __future__ import annotations

import datetime as dt
import html
import json

from . import diagram_svg, faithful, keywords, md, schedule_svg

CSS = """
*{box-sizing:border-box}
body{margin:0;color:#18293a;background:#fff;font:16px/1.75 "Malgun Gothic","Apple SD Gothic Neo",sans-serif;
     word-break:keep-all;overflow-wrap:anywhere}
article{max-width:54rem;margin:auto;padding:clamp(1.15rem,5vw,3.6rem)}
header{padding-block:0 1.15rem;border-bottom:2px solid var(--accent);margin-bottom:1.5rem}
header p{font-size:.85rem;color:var(--accent);font-weight:700;margin:0 0 .35rem}
h1,h2,h3,h4,h5,h6{line-height:1.35;text-wrap:balance;break-after:avoid;letter-spacing:-.02em}
h1{font-size:clamp(1.65rem,3.8vw,2.15rem);margin:0}
h2{color:var(--accent);font-size:1.32rem;margin:1.8rem 0 .7rem}
h3{font-size:1.08rem;margin:1.3rem 0 .5rem}
p{margin:.5rem 0 1rem;orphans:2;widows:2}
ul,ol{margin:.5rem 0 1rem;padding-left:1.55rem}
li+li{margin-top:.38rem}li>ul,li>ol{margin:.25rem 0}
li::marker{color:var(--accent);font-weight:700}
a{color:var(--accent);text-underline-offset:.22em}
a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
nav{background:var(--wash);padding:1rem 1.25rem;margin-bottom:1.6rem}
nav h2{margin:1.1rem 0 .35rem;font-size:1rem}
nav h2:first-child{margin-top:0}nav a{display:block;font-size:.94rem;line-height:1.55;margin:.38rem 0}
nav .sub{margin-left:1rem}
main,section{min-width:0}
section{scroll-margin-top:1rem}
blockquote{padding:.2rem 1rem;border-left:3px solid var(--accent);background:var(--wash);margin:1rem 0}
blockquote p{margin:.4rem 0}
hr{border:0;border-top:1px solid #cfd8df;margin:1.8rem 0}
pre,code{font: .91em/1.6 ui-monospace,Consolas,monospace;background:#f2f5f7}
pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:.85rem 1rem;tab-size:4}
code{padding:.08rem .2rem}
.scroll{max-width:100%;overflow:auto;margin:.6rem 0 1.1rem}
table{width:100%;border-collapse:collapse;font-size:.94rem;line-height:1.5;font-variant-numeric:tabular-nums}
th,td{border-bottom:1px solid #d7dfe5;padding:.6rem .75rem;text-align:left;vertical-align:top;min-width:5rem}
th{color:white;background:var(--accent);font-size:.91rem}
tr{break-inside:avoid}tbody tr:nth-child(even){background:#f5f8fa}
.n{text-align:right}.c{text-align:center}
.caption{display:block;font-size:.88rem;margin:.85rem 0 .3rem;color:var(--accent);break-after:avoid}
figure,svg,img{max-width:100%;height:auto}
[data-part=lead]>h2+p,[data-part=question]>h2+p{font-size:1.16rem;line-height:1.6;font-weight:600}
[data-part=risk]{border-left:3px solid #ae6617;padding:.1rem 1.1rem}
[data-part=risk]>h2{color:#884807;margin-top:.35rem}
[data-part=decision],[data-part=example],[data-part=abstract]{padding:.85rem 1.25rem;background:var(--wash);margin:1.25rem 0}
:is([data-part=risk],[data-part=decision],[data-part=example],[data-part=abstract])>:last-child{margin-bottom:.25rem}
:is([data-part=decision],[data-part=example],[data-part=abstract])>h2{margin-top:0}
[data-part=references]{font-size:.92rem;border-top:1px solid #c7d1db;margin-top:1.5rem}
[data-part=references] h2{font-size:1.06rem;margin-top:1rem}
[data-part=checklist] ul{padding-inline-start:0;list-style:none}
[data-part=steps] ol{line-height:1.65;padding-left:1.8rem}
[data-part=steps] ol>li{padding:.4rem 0 .55rem .45rem;border-bottom:1px solid #dae1e7}
[data-part=steps] ol>li::marker{font-size:1.1em}
[data-part=metrics] tbody td:last-child{font-weight:700;color:var(--accent);font-size:1.08em}
[data-part=matrix] td:first-child,[data-part=people] td:first-child{background:var(--wash);font-weight:700}
[data-part=timeline] li{border-left:2px solid var(--accent);padding-left:1rem;list-style:none}
[data-part=qa] h3{font-size:1.16rem;border-top:1px solid #cdd9e4;padding:.9rem 0 .1rem;color:var(--accent)}
[data-part=qa] h3+p{margin-left:1rem}
[data-writing=paper]{font-family:Georgia,"Batang","AppleMyungjo",serif;line-height:1.9}
[data-writing=paper] header{text-align:center}
[data-writing=paper] section:not([data-part=abstract]) p+p{text-indent:1em}
[data-writing=paper] :is(th,td){background:#fff;color:#18293a}
[data-writing=paper] th{border-top:2px solid var(--accent);border-bottom:1px solid var(--accent)}
[data-writing=business] ul{list-style-type:circle}
[data-writing=executive] [data-part=lead]>h2+p{font-size:1.33rem}
[data-writing=slides] section{border-top:3px solid var(--accent);padding:1.1rem 0;break-inside:avoid}
[data-writing=slides] h2{margin-top:0;font-size:1.45rem}
[data-writing=meeting] [data-part=action] td:first-child{font-weight:700}
[data-writing=experiment] [data-part=method]{border-block:1px solid #cad7e1}
[data-writing=study] [data-part=question]{border-top:2px dashed var(--accent);margin-top:1.7rem}
[data-writing=data] [data-part=evidence] table{font-variant-numeric:tabular-nums}
.compact{line-height:1.6}.compact h2{font-size:1.08rem;margin-top:1.25rem}
.compact section+section{margin-top:1.3rem}
.compact :is([data-part=risk],[data-part=decision],[data-part=example])>h2{margin-top:0}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(9rem,100%),1fr));gap:1rem;margin:.9rem 0 1.3rem}
.metrics div{border-top:2px solid var(--accent);padding:.65rem .2rem;break-inside:avoid}
.metrics dt{font-size:.89rem;font-weight:600;color:#43566a}
.metrics dd{font-size:1.5rem;font-weight:700;line-height:1.3;color:var(--accent);margin:.35rem 0 0}
@media(min-width:58rem){
 article.indexed{max-width:75rem;display:grid;grid-template-columns:minmax(11rem,14rem) minmax(0,1fr);column-gap:2.5rem}
 .indexed header{grid-column:1/-1}
 .indexed nav{position:sticky;top:1rem;max-height:calc(100vh - 2rem);overflow:auto;align-self:start}
 .indexed main>:first-child>h2:first-child{margin-top:0}
 [data-writing=business] section{display:grid;grid-template-columns:8rem minmax(0,1fr);column-gap:1.25rem;
  border-top:1px solid #ccd9e6;padding-top:.7rem}
 [data-writing=business] section>h2{grid-column:1;margin-top:.5rem}
 [data-writing=business] section>:not(h2){grid-column:2}
}
@media print{
 @page{size:A4;margin:17mm}
 body{font-size:10.5pt;line-height:1.55}article,article.indexed{padding:0;display:block;max-width:none}
 .indexed nav{position:static;max-height:none}
 th{color:#111;border-top:1pt solid #334455}table,th,td{font-size:9.5pt}
 td,th{min-width:0;padding:4pt}.scroll{overflow:visible}
 p,ul,ol{margin:.4em 0 .6em}h2{margin:.8em 0 .3em}
 [data-writing=slides] section+section{break-before:page}
}
"""


def figure(block, number):
    lang, source = block.data
    if lang in diagram_svg.LANGS:
        return diagram_svg.figure_html(lang, source, number, download=False)[0]
    if lang in ("timeline", "kanban"):
        return schedule_svg.figure_html(lang, source, dt.date.today())[0]
    if lang == "chart":
        try:
            return faithful.chart(json.loads(source))
        except (ValueError, TypeError, RecursionError):
            pass
    return ""


def metrics(block, marks):
    data = md.blocks(block.label)
    if len(data) != 1 or data[0]["type"] != "table":
        return ""
    header, rows = data[0]["head"], data[0]["rows"]
    if (len(header) != 2 or not 1 <= len(rows) <= 5 or
            any(not v or len(v) > 22 for row in rows for v in row)):
        return ""
    caption = " / ".join(marks.inline(c) for c in header)
    values = "".join(f"<div><dt>{marks.inline(k)}</dt><dd>{marks.inline(v)}</dd></div>" for k, v in rows)
    return f'<strong class="caption">{caption}</strong><dl class="metrics">{values}</dl>'


def build(items, links, fmt):
    esc = html.escape
    marks = md._Marks(auto=False)
    heading = items[0].label if items and items[0].kind == "title" else ""
    title = heading or (fmt.name if fmt.key != "general" else "조사 보고서")
    cls = ("indexed " if links else "") + ("compact" if fmt.compact else "")
    out = ['<!doctype html><html lang="ko"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width,initial-scale=1">',
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
           f"<title>{esc(md.plain(title))}</title><style>", faithful.css(), diagram_svg.page_css(), keywords.CSS, CSS,
           f":root{{--accent:#{fmt.accent};--wash:#{fmt.wash}}}</style></head><body>",
           f'<article data-writing="{fmt.key}" class="{cls.strip()}"><header>']
    if heading and fmt.key != "general":
        out.append(f"<p>{esc(fmt.name)}</p>")
    out.append(f"<h1>{marks.inline(title)}</h1></header>")
    if links:
        out.append('<nav aria-label="문서 목차">')
        for name, group in links:
            out.append(f"<h2>{name}</h2>")
            for block in group:
                sub = ' class="sub"' if block.level > 2 else ""
                out.append(f'<a href="#{block.anchor}"{sub}>{esc(md.plain(block.label))}</a>')
        out.append("</nav>")
    out.append("<main>")
    section = False
    count = 0
    for index, b in enumerate(items):
        if index == 0 and heading:
            continue
        if b.kind in ("section", "title") and b.level <= 2:
            if section:
                out.append("</section>")
            out.append(f'<section data-part="{b.part}">')
            section = True
        if b.kind in ("title", "section"):
            ident = f' id="{b.anchor}"' if b.anchor else ""
            out.append(f"<h{b.level}{ident}>{marks.inline(b.label)}</h{b.level}>")
        elif b.anchor:
            out.append(f'<strong class="caption" id="{b.anchor}">{marks.inline(b.label)}</strong>')
        elif b.kind == "rows":
            cards = metrics(b, marks) if b.part == "metrics" else ""
            out.append(cards or marks.blocks(md.blocks(b.label)))
        elif b.kind == "code":
            count += 1
            out.append(figure(b, count) or f"<pre>{esc(b.data[1])}</pre>")
        elif b.kind == "paragraph":
            out.append(f"<p>{marks.inline(b.label, md.PROSE)}</p>")
        elif b.kind == "prose":
            out.append(marks.blocks(b.data))
    if section:
        out.append("</section>")
    return "".join(out) + "</main></article></body></html>"
