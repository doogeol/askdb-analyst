"""Synthetic pictures with known contents (docs/design-spec-images.md §3.1): PNGs written by hand (5x7 dot
font), a PDF holding bitmaps, a pptx holding pictures, and a scripted OCR engine."""
import random
import struct
import zipfile
import zlib
from pathlib import Path

from askdb import imgtools, wiki_ocr


def picture(items, width=320, height=120, scale=3, seed=1):
    """(png, truth): `items` [(text, x, y)] drawn in dark dots on light noise (so the file is not tiny, as a
    real picture). truth: [{"t","x","y","w","h"}] the exact box of every word."""
    rng = random.Random(seed)
    pixels = bytearray(rng.randrange(225, 256) for _ in range(width * height))
    truth = []
    for text, x, y in items:
        for word_at, word in _words(text):
            rows = imgtools.font_rows(word)
            left = x + word_at * 6 * scale
            for ry, row in enumerate(rows):
                for rx, bit in enumerate(row):
                    if bit == "1":
                        for dy in range(scale):
                            at = (y + ry * scale + dy) * width + left + rx * scale
                            pixels[at:at + scale] = b"\x00" * scale
            truth.append({"t": word, "x": left, "y": y, "w": len(rows[0]) * scale, "h": 7 * scale})
    return imgtools.png_encode(width, height, 1, bytes(pixels)), truth


def _words(text):
    at = 0
    for word in text.split(" "):
        yield at, word
        at += len(word) + 1


class Engine:
    """An OCR engine that says what it is told: the same Reading for every file, or one made from the size."""
    name, label = "fake", "시험용"

    def __init__(self, words=None, max_side=8000, fail=None, text=None):
        self.words, self.max_side, self.fail, self.text, self.asked = words, max_side, fail, text, []

    def available(self):
        return True, ""

    def read_words(self, paths):
        out = {}
        for path in paths:
            known = imgtools.sniff(path.read_bytes())
            self.asked.append((path.name, known.width, known.height))
            if self.fail:
                out[path] = wiki_ocr.Failed(self.fail)
            elif self.words is not None:
                text = self.text if self.text is not None else " ".join(w["t"] for w in self.words)
                out[path] = wiki_ocr.Reading(text, [dict(w) for w in self.words], known.width, known.height)
            else:  # one word that fills the middle of the file
                out[path] = wiki_ocr.Reading(f"T{known.width}x{known.height}",
                                             [{"t": f"T{known.width}x{known.height}", "x": 1, "y": 2,
                                               "w": known.width // 2, "h": known.height // 2}], known.width, known.height)
        return out


def jpeg_header(width, height):
    """Enough of a JPEG for its size to be read (not decodable)."""
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + sof + b"\x00" * 2500 + b"\xff\xd9"


def pdf_with_images(pages):
    """A PDF whose page k shows the images `pages[k]` (list of ("gray", w, h, bytes) | ("jpeg", w, h, bytes) |
    ("ref", n) for the n-th image made before, shared)."""
    objects, made = [], []

    def add(body):
        objects.append(body)
        return len(objects)

    add(None)  # catalog, set below
    add(None)  # pages
    kids = []
    for shown in pages:
        names, xobjects = [], []
        for item in shown:
            if item[0] == "ref":
                number = made[item[1]]
            else:
                kind, w, h, data = item
                if kind == "gray":
                    raw = zlib.compress(data)
                    head = (f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceGray "
                            f"/BitsPerComponent 8 /Filter /FlateDecode /Length {len(raw)} >>").encode()
                else:
                    raw = data
                    head = (f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB "
                            f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(raw)} >>").encode()
                number = add(head + b"\nstream\n" + raw + b"\nendstream")
                made.append(number)
            xobjects.append(f"/Im{number} {number} 0 R")
            names.append(f"q 100 0 0 100 10 10 cm /Im{number} Do Q")
        content = " ".join(names).encode()
        c = add(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        page = add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Contents {c} 0 R "
                   f"/Resources << /XObject << {' '.join(xobjects)} >> >> >>".encode())
        kids.append(page)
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


def pptx(path: Path, slides, layout_media=None):
    """`slides`: [[(name, bytes)]] pictures of each slide."""
    done = set()
    with zipfile.ZipFile(path, "w") as z:
        for k, shown in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{k}.xml",
                       '<p:sld xmlns:p="p" xmlns:a="a"><a:t>Slide %d</a:t></p:sld>' % k)
            rels = "".join(f'<Relationship Id="r{i}" Target="../media/{n}"/>' for i, (n, _) in enumerate(shown))
            z.writestr(f"ppt/slides/_rels/slide{k}.xml.rels", f"<Relationships>{rels}</Relationships>")
            for name, data in shown:
                if name not in done:
                    done.add(name)
                    z.writestr(f"ppt/media/{name}", data)
        for name, data in (layout_media or []):
            z.writestr(f"ppt/media/{name}", data)
            z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels",
                       f'<Relationships><Relationship Target="../media/{name}"/></Relationships>')
