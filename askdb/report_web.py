"""Standalone, print-friendly documents. Content and links pass through the app's Markdown renderer."""
from __future__ import annotations

import datetime as dt
import html

from . import diagram_svg, faithful, keywords, md, report_visuals, schedule_svg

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
p:has(>strong:only-child):has(+.caption,+figure,+.fx-kpi){break-after:avoid}
.fx-kpi{margin-inline-end:.6rem;max-width:100%;vertical-align:top}
.fx-kpi strong{color:var(--accent)}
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
[data-part=verification]{--accent:#135845;--wash:#e8f5f0}
[data-part=recovery]{--accent:#87490f;--wash:#fff3e5}
:is([data-part=requirements],[data-part=verification],[data-part=contract],[data-part=transition],[data-part=budget],
    [data-part=recovery]) td:first-child{background:var(--wash);color:var(--accent);font-weight:700}
[data-part=budget] td:nth-last-child(2){font-weight:700}
[data-part=verification]>h2,[data-part=recovery]>h2{border-bottom:2px solid var(--accent);padding-bottom:.3rem}
[data-writing=protocol] [data-part=contract] td,[data-writing=developer_application] [data-part=contract] td:first-child{
  font-family:ui-monospace,Consolas,"Malgun Gothic",monospace}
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


SPEC_CSS = """
header{margin-bottom:1.15rem}
header a,.back{font-weight:600;font-size:.86rem}
header a{display:inline-block;margin-top:.65rem}
nav{border-radius:.45rem;padding:1.1rem;scrollbar-width:thin}
nav a{text-decoration:none;color:#24455b;padding:.23rem .2rem;margin:.1rem 0;line-height:1.45}
nav a:hover,nav a:focus-visible{text-decoration:underline;background:white}
nav h2{padding-bottom:.3rem;border-bottom:1px solid #b3cbd9}
nav div+div{margin-top:1.2rem}
nav strong{display:block;margin-top:1rem;font-size:.8rem;color:var(--accent)}
main>p:first-child{color:#435665;font-size:.92rem;margin-top:0}
main section[data-part]{margin:0 0 2.85rem;background:none;border:0;border-top:1px solid #afc5d4;padding:1.2rem 0 0}
section .band{display:flex;align-items:baseline;gap:.75rem;justify-content:space-between}
.band strong{font-size:.82rem;letter-spacing:.02em;color:var(--accent)}
main section[data-part] h2{font-size:1.57rem;margin:.45rem 0 1rem}
main section[data-part] h3{font-size:1.08rem;margin-top:1.35rem}
section h3:last-of-type{color:var(--accent)}
main .dg-fig svg{margin-inline:auto}
main .scroll{border:1px solid #d7e0e7;border-radius:.3rem}
main .scroll tr:last-child td{border-bottom:0}
main :target{scroll-margin:4rem;outline:3px solid #a3cbe4;outline-offset:4px}
@media screen and (max-width:57.99rem){
 nav{max-height:min(35vh,20rem);overflow:auto}
}
@media screen and (max-width:40rem){
 article{padding:.92rem}
 main .scroll :is(table,tbody,tr){display:block}
 main .scroll thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
 main .scroll td[data-field]{display:grid;grid-template-columns:minmax(4rem,30%) minmax(0,1fr);
   padding:.42rem .6rem;gap:.5rem;text-align:left;border:0}
 td[data-field]::before{content:attr(data-field);font-weight:600}
 .scroll tr+tr{border-top:1px solid #cddae5}
 .scroll td:first-child{font-weight:700;color:var(--accent)}
}
@media print{
 @page{size:A4;margin:16mm}
 article.indexed{display:block;max-width:none}
 header a,.back{display:none}
 .indexed nav{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12pt;padding:0;background:none}
 nav div+div{margin:0}nav a{font-size:8.5pt;padding:1pt 0;line-height:1.28}
 nav strong{font-size:9pt;margin-top:5pt}
 main>p:first-child{font-size:10pt}
 main section[data-part]{break-before:page;margin:0;padding:4pt 0 0}
 main section[data-part] h2{font-size:17pt;margin:6pt 0 8pt}
 main section[data-part] h3{font-size:12pt;margin:8pt 0 3pt}
 main section[data-part] p{margin:4pt 0 7pt;font-size:10.5pt;line-height:1.48}
 .dg-fig{margin-bottom:6pt}
 .dg-qa{display:none}
 main .dg-fig.dg-wide svg,main .dg-fig svg{width:auto;max-width:100%;height:auto;max-height:72mm}
 main .scroll{margin:4pt 0 6pt;border-radius:0}main th{color:var(--accent);background:#fff}
 main th,main td{padding:3.2pt 4pt;line-height:1.4;font-size:9.5pt}
 .caption{margin:.35em 0 .2em;font-size:9pt}
}
"""


def directory(links, fmt):
    out = ['<nav aria-label="문서 목차" id="contents">']
    for name, group in links:
        out.append(f"<div><h2>{name}</h2>")
        last = None
        for block in group:
            if fmt.specification and block.kind == "section":
                bucket = fmt.section(block.label).get("group", "추가 내용")
                if last != bucket:
                    out.append(f"<strong>{html.escape(bucket)}</strong>")
                    last = bucket
            sub = ' class="sub"' if block.level > 2 else ""
            out.append(f'<a href="#{block.anchor}"{sub}>{html.escape(md.plain(block.label))}</a>')
        out.append("</div>")
    out.append("</nav>")
    return "".join(out)


def figure(block, number):
    lang, source = block.data
    if lang in diagram_svg.LANGS:
        return diagram_svg.figure_html(lang, source, number, download=False)[0]
    if lang in ("timeline", "kanban"):
        return schedule_svg.figure_html(lang, source, dt.date.today())[0]
    data = report_visuals.read(block)
    if data and lang == "kpi":
        return faithful.View(apps=False).kpi(data["label"], report_visuals.metric_text(data["value"]))
    if data and lang == "chart":
        try:
            figure_html = faithful.chart(data)
        except (ValueError, ArithmeticError, StopIteration):
            figure_html = ""
        if figure_html:
            return figure_html
        table = report_visuals.chart_table(data)
        return faithful.View(apps=False).table(table["head"], table["rows"])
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
           f"<title>{esc(md.plain(title))}</title><style>", faithful.css(), diagram_svg.page_css(), keywords.CSS, CSS, SPEC_CSS if fmt.specification else "",
           f":root{{--accent:#{fmt.accent};--wash:#{fmt.wash}}}</style></head><body>",
           f'<article data-writing="{fmt.key}" class="{cls.strip()}"><header>']
    if heading and fmt.key != "general" and not (fmt.specification and title == fmt.name):
        out.append(f"<p>{esc(fmt.name)}</p>")
    out.append(f"<h1>{marks.inline(title)}</h1>")
    if fmt.specification and links:
        out.append('<a href="#content">본문으로 이동 ↓</a>')
    out.append("</header>")
    if links:
        out.append(directory(links, fmt))
    out.append('<main id="content">' if fmt.specification else "<main>")
    section = False
    count = 0
    for index, b in enumerate(items):
        if index == 0 and heading:
            continue
        if b.kind in ("section", "title") and b.level <= 2:
            if section:
                out.append("</section>")
            out.append(f'<section data-part="{b.part}">')
            if fmt.specification and links:
                bucket = fmt.section(b.label).get("group", "추가 내용")
                out.append(f'<div class="band"><strong>{esc(bucket)}</strong><a class="back" href="#contents">목차로 ↑</a></div>')
            section = True
        if b.kind in ("title", "section"):
            ident = f' id="{b.anchor}"' if b.anchor else ""
            out.append(f"<h{b.level}{ident}>{marks.inline(b.label)}</h{b.level}>")
        elif b.anchor:
            out.append(f'<strong class="caption" id="{b.anchor}">{marks.inline(b.label)}</strong>')
        elif b.kind == "rows":
            cards = metrics(b, marks) if b.part == "metrics" else ""
            out.append(cards or marks.blocks(md.blocks(b.label), field_labels=fmt.specification))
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
