"""Synthetic converted-HTML fixtures, each written from the documented markup of its converter (no real
converter output has been seen). Pictures are tiny PNGs written with zlib."""
from __future__ import annotations

import base64
import struct
import zlib

FILLER = ("the source device sink panel receiver link lane rate main stream attribute field value bit "
          "register controller state when after before shall should each frame line pixel clock data").split()


def png(w=40, h=30, color=(200, 200, 200)) -> bytes:
    row = b"\x00" + bytes(color) * w

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * h)) + chunk(b"IEND", b""))


def uri(data: bytes, mime="image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def sentence(k: int) -> str:
    return " ".join(FILLER[(k * 7 + i) % len(FILLER)] for i in range(9)).capitalize() + "."


HEADS = [("1", "Introduction"), ("1.1", "Scope"), ("2", "Link Training"), ("2.1", "Clock Recovery"),
         ("3", "Registers"), ("3.1", "Address Map")]
STEPS = ["The source reads the capability field.", "The source writes the link rate.",
         "The source sends pattern one.", "The sink reports clock recovery done."]
ROWS = [("00100h", "LINK_BW_SET", "Link rate"), ("00101h", "LANE_COUNT_SET", "Lane count"),
        ("00102h", "TRAINING_PATTERN_SET", "Pattern"), ("00103h", "LINK_QUAL_SET", "Quality"),
        ("00104h", "SINK_COUNT", "Sinks")]


def pdf2htmlex(pages=12, with_bg=True, hidden=False, pua=False, spacer=True) -> str:
    """pdf2htmlEX markup: .pf pages, .t text lines with x/y/h/fs classes, spacer spans, one background picture per page."""
    css = ["body{margin:0}.pf{position:relative;background-color:white;overflow:hidden;margin:0;border:0}",
           ".pc{position:absolute;border:0;padding:0;margin:0;top:0;left:0;width:100%;height:100%;overflow:hidden;display:block}",
           ".t{position:absolute;white-space:pre;transform-origin:0 100%}.bi{position:absolute;border:0;margin:0}",
           ".w0{width:892px}.h0{height:1262px}.fs0{font-size:16px}.fs1{font-size:29px}.fs2{font-size:21px}",
           "._{display:inline-block;width:0}._3{display:inline-block;width:12.5px}.x0{left:67px}.x1{left:300px}.x2{left:500px}",
           "@media print{.x0{left:50pt}.x9{left:1pt}}",
           "@font-face{font-family:ff1;src:url(%s) format('woff')}" % uri(b"wOFF" + b"\0" * 5000, "application/font-woff"),
           ".fc0{color:#000}.hid{opacity:0}"]
    body, outline = [], []
    ys = iter(range(1100, 0, -26))
    n_line = 0
    def y(k):
        return f"y{k}"
    for pg in range(1, pages + 1):
        css.append(f".pg{pg}{{}}")
        lines = []
        top = 1180
        def emit(text, x="x0", fs="fs0", bottom=None, extra=""):
            nonlocal top
            bottom = bottom if bottom is not None else top
            cname = f"y{bottom}"
            css.append(f".{cname}{{bottom:{bottom}px}}") if f".{cname}{{" not in "".join(css[-40:]) else None
            sp = '<span class="_ _3"></span>' if spacer else " "
            html = text.replace("  ", sp).replace(" ", sp if spacer else " ")
            lines.append(f'<div class="t m0 {x} h0 {cname} {fs} fc0 sc0 ls0 ws0 {extra}">{html}</div>')
            top -= 30
        emit("VESA Confidential Header", bottom=1235)
        emit(str(pg), bottom=30)
        if pg == 1:
            emit("Contents", fs="fs1")
        else:
            idx = pg - 2
            head = HEADS[idx % len(HEADS)]
            if idx < len(HEADS):
                emit(f"{head[0]} {head[1]}", fs="fs2")
                outline.append((f"{head[0]} {head[1]}", pg, 0 if "." not in head[0] else 1))
            for k in range(3):
                emit(sentence(pg * 5 + k))
            if pg == 4:  # a numbered procedure
                for k, st in enumerate(STEPS, 1):
                    emit(f"{k}. {st}")
            if pg == 6:  # a table with a caption
                emit("Table 3-1 Register map", fs="fs0")
                for r in (("Address", "Name", "Use"),) + tuple(ROWS):
                    for x, cell in zip(("x0", "x1", "x2"), r):
                        css.append(f".yt{top}{{bottom:{top}px}}") if f"yt{top}" not in "".join(css[-10:]) else None
                        lines.append(f'<div class="t m0 {x} h0 yt{top} fs0 fc0">{cell}</div>')
                    top -= 30
            if pg == 8:  # a figure: words inside, then the caption
                for word in ("Source", "Sink", "AUX"):
                    emit(word)
                emit("Figure 2-1 Link training sequence")
        if with_bg:
            lines.insert(0, f'<img class="bi x0 y0 w0 h0" alt="" src="{uri(png(60, 80, (255 - pg, 250, 250)))}"/>')
        body.append(f'<div id="pf{pg:x}" class="pf w0 h0" data-page-no="{pg:x}"><div class="pc pc{pg:x} w0 h0">'
                    + "".join(lines) + "</div></div>")
    css.append(".y0{bottom:0}")
    out = "".join(f'<li><a class="l" href="#pf{p:x}" data-dest-detail=\'[{p},"XYZ",0,0,null]\'>{t}</a></li>'
                  for t, p, d in outline)
    return ('<!DOCTYPE html><html><head><meta charset="utf-8"/><meta name="generator" content="pdf2htmlEX"/>'
            "<title>dp21</title><style>" + "".join(css) + "</style></head><body>"
            f'<div id="sidebar"><div id="outline"><ul>{out}</ul></div></div><div id="page-container">'
            + "".join(body) + "</div></body></html>")


def pdf2htmlex_glyphs() -> str:
    page = ('<div id="pf1" class="pf w0 h0" data-page-no="1"><div class="pc pc1 w0 h0">'
            + "".join(f'<div class="t m0 x0 h0 y{k} fs0 fc0">\ue001\ue002\ue003\ue004 \ue005\ue006\ue007\ue008\ue009</div>'
                      for k in range(1, 12)) + "</div></div>")
    css = ".pf{position:relative}.t{position:absolute}.w0{width:892px}.h0{height:1262px}.fs0{font-size:16px}.x0{left:67px}" \
        + "".join(f".y{k}{{bottom:{k * 30}px}}" for k in range(1, 12))
    return ('<html><head><meta name="generator" content="pdf2htmlEX"/><style>' + css + "</style></head><body>"
            '<div id="page-container">' + page + "</div></body></html>")


def poppler(pages=3) -> str:
    css = "".join(f".ft{k}{{font-size:{s}px;font-family:Times;color:#000000}}" for k, s in ((0, 11), (1, 20), (2, 11)))
    body = []
    for pg in range(1, pages + 1):
        ps = [f'<p style="position:absolute;top:60px;left:81px;white-space:nowrap" class="ft01"><b>{pg}.0 Overview</b></p>'.replace("ft01", "ft1")]
        for k in range(5):
            ps.append(f'<p style="position:absolute;top:{110 + 24 * k}px;left:81px;white-space:nowrap" class="ft0">{sentence(pg + k)}</p>')
        body.append(f'<div id="page{pg}-div" style="position:relative;width:918px;height:1188px;">'
                    f'<img width="918" height="1188" src="{uri(png(30, 40))}" alt="background image"/>' + "".join(ps) + "</div>")
    return ('<!DOCTYPE HTML><html><head><title>spec</title><meta name="generator" content="pdftohtml 0.40"/>'
            "<style>" + css + "</style></head><body>" + "<hr/>".join(body) + "</body></html>")


def acrobat(img_src: str | None = None) -> str:
    img = img_src or uri(png(50, 40))
    return ('<!DOCTYPE html><html><head><meta charset="utf-8"/><meta name="generator" content="Adobe Acrobat 24.1"/>'
            "<title>Guide</title></head><body>"
            "<h1>1 Introduction</h1><p>" + sentence(1) + "</p><h2>1.1 Scope</h2><p>" + sentence(2) + "</p>"
            "<h1>2 Registers</h1><p>" + sentence(3) + "</p><p>Table 2-1 Register map</p>"
            "<table><tr><th>Address</th><th colspan=\"2\">Name and use</th></tr>"
            "<tr><td>00100h</td><td>LINK_BW_SET</td><td>Link rate</td></tr>"
            "<tr><td>00101h</td><td>LANE_COUNT_SET</td><td>Lane count</td></tr>"
            "<tr><td>00102h</td><td>TRAINING_PATTERN_SET</td><td>Pattern</td></tr></table>"
            f'<figure><img src="{img}" alt="link diagram"/><figcaption>Figure 2-1 Link diagram</figcaption></figure>'
            "<h1>3 Procedure</h1><ol><li>The source reads the field.</li><li>The source writes the rate.</li>"
            "<li>The source sends pattern one.</li></ol></body></html>")


def word(img_src: str) -> str:
    return ('<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word">'
            '<head><meta name="Generator" content="Microsoft Word 15"/><style>p.MsoNormal{mso-style-parent:"";margin:0}</style></head>'
            '<body><h1>1 Overview</h1><p class="MsoNormal">' + sentence(4) + f'</p><p><img src="{img_src}" /></p>'
            "<p>Figure 1-1 Block diagram</p><h1>2 Details</h1><p>" + sentence(5) + "</p></body></html>")


def viewer(pages=6, layer=True) -> str:
    css = (".page{position:relative;width:850px;height:1100px}.pagepic{position:absolute;left:0;top:0;width:850px;height:1100px}"
           ".tl{position:absolute;color:transparent;font-size:14px}")
    body = []
    for pg in range(1, pages + 1):
        text = "".join(f'<div class="tl" style="left:60px;top:{80 + 20 * k}px">{sentence(pg + k)}</div>' for k in range(8)) if layer else ""
        body.append(f'<section class="page" id="page{pg}"><img class="pagepic" src="{uri(png(20, 30))}"/>{text}</section>')
    return ('<!DOCTYPE html><html><head><meta name="generator" content="BuildVu"/><style>' + css + "</style></head><body>"
            '<div class="pageArea">' + "".join(body) + "</div></body></html>")


def mhtml(html: str, image: bytes) -> bytes:
    b64 = base64.encodebytes(image).decode()
    return ("MIME-Version: 1.0\r\nContent-Type: multipart/related; boundary=\"----=_NextPart\"; type=\"text/html\"\r\n\r\n"
            "------=_NextPart\r\nContent-Type: text/html; charset=\"utf-8\"\r\nContent-Transfer-Encoding: 7bit\r\n"
            "Content-Location: file:///C:/x/doc.htm\r\n\r\n" + html + "\r\n"
            "------=_NextPart\r\nContent-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n"
            "Content-Location: image001.png\r\n\r\n" + b64.replace("\n", "\r\n") + "\r\n------=_NextPart--\r\n").encode()
