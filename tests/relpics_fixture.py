"""A folder of documents with pictures for 관련 그림 · 표 (tests and the browser check): a Word file with headings,
pictures and a table, a PDF with text and a picture on each page, a PowerPoint file with titled slides, an HTML
page with figures, a logo repeated on every slide and an icon. Every file is made here with PIL and zipfile."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path


def drawing(label: str, kind: str = "block", size=(480, 300), hue: int = 0) -> bytes:
    """A PNG that looks like what it says: boxes and arrows, a timing chart, a photo-like gradient, a graph."""
    from PIL import Image, ImageDraw

    w, h = size
    colors = [(37, 125, 224), (244, 114, 48), (0, 184, 148), (106, 76, 226), (236, 70, 71), (242, 166, 0)]
    base = colors[hue % len(colors)]
    picture = Image.new("RGB", size, (250, 250, 252))
    d = ImageDraw.Draw(picture)
    if kind == "block":
        boxes = [(30, 110), (190, 110), (350, 110)]
        for n, (x, y) in enumerate(boxes):
            d.rectangle([x, y, x + 110, y + 70], outline=base, width=4, fill=(235, 242, 252))
            d.text((x + 18, y + 28), ["CPU", "PMIC", "DRAM"][n], fill=(20, 20, 30))
            if n:
                d.line([x - 50, y + 35, x, y + 35], fill=(40, 40, 40), width=3)
                d.polygon([(x, y + 35), (x - 10, y + 29), (x - 10, y + 41)], fill=(40, 40, 40))
    elif kind == "timing":
        for row, name in enumerate(("VDD", "RESET", "CLK")):
            y = 70 + row * 70
            d.text((10, y - 6), name, fill=(20, 20, 30))
            points, high = [], False
            for x in range(70, w - 10, 40 if name == "CLK" else 120):
                points += [(x, y + (0 if high else 30)), (x, y + (30 if high else 0))]
                high = not high
            d.line(points, fill=base, width=3)
    elif kind == "graph":
        d.line([40, h - 40, w - 20, h - 40], fill=(60, 60, 60), width=2)
        d.line([40, 20, 40, h - 40], fill=(60, 60, 60), width=2)
        d.line([(40 + i * 40, h - 40 - (i * i * 3) % (h - 80)) for i in range((w - 60) // 40)], fill=base, width=4)
    else:  # photo-like
        for y in range(h):
            d.line([0, y, w, y], fill=(base[0] * y // h, base[1] * y // h + 40, 160))
        d.ellipse([w // 3, h // 4, w // 3 + 140, h // 4 + 140], fill=(250, 230, 180))
    d.rectangle([0, 0, w - 1, h - 1], outline=(200, 200, 210))
    d.text((12, 10), label, fill=(30, 30, 40))
    out = io.BytesIO()
    picture.save(out, "PNG")
    return out.getvalue()


def _docx(path: Path, pictures: list[tuple[str, str, bytes]], table: bool = True) -> None:
    """pictures: [(heading, alt, png)] — each under its own heading with a paragraph of words."""
    body, rels, media = [], [], []
    for n, (heading, alt, data) in enumerate(pictures, 1):
        body.append(f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>{heading}</w:t></w:r></w:p>')
        body.append(f'<w:p><w:r><w:t>{heading} 절의 설명입니다. 전원을 켠 뒤 리셋을 풀고 클록을 확인한다.</w:t></w:r></w:p>')
        body.append(f'<w:p><w:r><w:drawing><wp:docPr id="{n}" name="Picture {n}" descr="{alt}"/>'
                    f'<a:blip r:embed="rId{n + 10}"/></w:drawing></w:r></w:p>')
        rels.append(f'<Relationship Id="rId{n + 10}" Target="media/image{n}.png"/>')
        media.append((f"word/media/image{n}.png", data))
    if table:
        body.append('<w:p><w:pPr><w:pStyle w:val="Caption"/></w:pPr><w:r><w:t>표 1 전원 레일 전압</w:t></w:r></w:p>'
                    '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>레일</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>전압</w:t></w:r></w:p></w:tc></w:tr>'
                    '<w:tr><w:tc><w:p><w:r><w:t>VDD_CORE</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>0.9V</w:t></w:r></w:p></w:tc></w:tr>'
                    '<w:tr><w:tc><w:p><w:r><w:t>VDD_IO</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>1.8V</w:t></w:r></w:p></w:tc></w:tr></w:tbl>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<w:document><w:body>{"".join(body)}</w:body></w:document>')
        z.writestr("word/_rels/document.xml.rels", f'<Relationships>{"".join(rels)}</Relationships>')
        for name, data in media:
            z.writestr(name, data)


def _pptx(path: Path, slides: list[tuple[str, str, list[tuple[str, bytes]]]]) -> None:
    """slides: [(title, words, [(alt, png)])]."""
    seen = {}
    with zipfile.ZipFile(path, "w") as z:
        for k, (title, words, pictures) in enumerate(slides, 1):
            pics, rels = [], []
            for i, (alt, data) in enumerate(pictures):
                name = seen.setdefault(data, f"image{len(seen) + 1}.png")
                rels.append(f'<Relationship Id="r{i}" Target="../media/{name}"/>')
                pics.append(f'<p:pic><p:nvPicPr><p:cNvPr id="{i + 3}" name="Pic {i}" descr="{alt}"/></p:nvPicPr>'
                            f'<p:blipFill><a:blip r:embed="r{i}"/></p:blipFill></p:pic>')
                if f"ppt/media/{name}" not in z.namelist():
                    z.writestr(f"ppt/media/{name}", data)
            z.writestr(f"ppt/slides/slide{k}.xml",
                       '<p:sld xmlns:p="p" xmlns:a="a" xmlns:r="r"><p:cSld><p:spTree>'
                       f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>{title}</a:t></a:r></a:p></p:txBody></p:sp>'
                       f'<p:sp><p:txBody><a:p><a:r><a:t>{words}</a:t></a:r></a:p></p:txBody></p:sp>'
                       f'{"".join(pics)}</p:spTree></p:cSld></p:sld>')
            z.writestr(f"ppt/slides/_rels/slide{k}.xml.rels", f"<Relationships>{''.join(rels)}</Relationships>")


def _pdf(pages: list[tuple[str, int, int, bytes]]) -> bytes:
    """pages: [(text, width, height, jpeg)] — ASCII text above one picture each."""
    objects = [None, None, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text, w, h, raw in pages:
        objects.append((f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB "
                        f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(raw)} >>").encode() + b"\nstream\n" + raw + b"\nendstream")
        image = len(objects)
        lines = " ".join(f"BT /F1 11 Tf 40 {760 - 16 * i} Td ({part}) Tj ET" for i, part in enumerate(text.split("\n")))
        content = f"{lines} q 300 0 0 {300 * h // w} 40 300 cm /Im{image} Do Q".encode()
        objects.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        c = len(objects)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {c} 0 R "
                       f"/Resources << /Font << /F1 3 0 R >> /XObject << /Im{image} {image} 0 R >> >> >>".encode())
        kids.append(len(objects))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return bytes(out)


def _jpeg(label: str, kind: str, hue: int, size=(360, 240)) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.open(io.BytesIO(drawing(label, kind, size, hue))).convert("RGB").save(out, "JPEG", quality=85)
    return out.getvalue()


def make(folder: Path) -> Path:
    """Writes the documents into `folder` and returns it."""
    folder.mkdir(parents=True, exist_ok=True)
    logo = drawing("ACME", "photo", (200, 80), hue=3)
    power = drawing("Power block diagram", "block", hue=0)  # also on slide 3: one picture, two places
    _docx(folder / "board-guide.docx", [
        ("전원 순서", "전원 순서 블록 다이어그램", power),
        ("리셋 타이밍", "리셋 타이밍도", drawing("Reset timing", "timing", hue=1)),
        ("보드 사진", "보드 윗면 사진", drawing("Board photo", "photo", hue=2)),
    ])
    _pptx(folder / "review.pptx", [
        ("검토 개요", "검토 범위와 일정", [("로고", logo)]),
        ("클록 구성", "PLL 과 클록 트리 구성도", [("로고", logo), ("클록 트리 구성도", drawing("Clock tree", "block", hue=4))]),
        ("온도 그래프", "부하에 따른 온도 상승 그래프", [("로고", logo), ("온도 그래프", drawing("Temperature graph", "graph", hue=5)),
                                                ("전원 블록", power)]),
        ("결론", "다음 단계", [("로고", logo)]),
        ("부록", "참고 자료", [("로고", logo)]),
        ("연락처", "담당", [("로고", logo)]),
    ])
    (folder / "spec.pdf").write_bytes(_pdf([
        ("Power rails overview\nVDD_CORE supplies the CPU cluster.", 360, 240, _jpeg("Power rails", "block", 0)),
        ("Reset sequence\nRESET_N must stay low for 10 ms after VDD is stable.", 360, 240, _jpeg("RESET_N timing", "timing", 4)),
        ("Clock tree\nThe PLL locks within 200 us.", 360, 240, _jpeg("PLL lock", "graph", 2)),
    ]))
    import base64

    shot = base64.b64encode(drawing("Settings screen", "photo", (520, 320), hue=1)).decode()
    flow = base64.b64encode(drawing("Boot flow", "block", hue=3)).decode()
    (folder / "manual.html").write_text(
        "<html><body><h1>사용 설명서</h1><h2>설정 화면</h2><p>설정 화면에서 네트워크를 켠다.</p>"
        f"<figure><img src='data:image/png;base64,{shot}' alt='설정 화면 캡처'><figcaption>설정 화면 캡처</figcaption></figure>"
        "<h2>부팅 흐름</h2><p>부팅은 ROM, 부트로더, 커널 순서로 진행된다.</p>"
        f"<figure><img src='data:image/png;base64,{flow}'><figcaption>부팅 순서도</figcaption></figure>"
        "</body></html>", encoding="utf-8")
    (folder / "icon.png").write_bytes(drawing("i", "photo", (24, 24)))
    return folder
