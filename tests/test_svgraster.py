"""askdb/svgraster.py: a small SVG subset drawn to PNG with Pillow, safely."""
import base64
import io
import socket
import urllib.request

import pytest
from PIL import Image

from askdb import diagram_svg, svgraster
from askdb.svgraster import SvgRasterError, can_rasterise, rasterise

NS = 'xmlns="http://www.w3.org/2000/svg"'


def img(svg, **kw):
    png, w, h = rasterise(svg, **kw)
    image = Image.open(io.BytesIO(png)).convert("RGB")
    assert image.size == (w, h)
    return image


def pixels(image):
    return getattr(image, "get_flattened_data", image.getdata)()


def near(a, b, tol=12):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def has_colour(image, rgb, tol=12):
    small = image.resize((image.size[0] // 2 or 1, image.size[1] // 2 or 1), Image.NEAREST)
    return any(near(p, rgb, tol) for p in pixels(small))


def test_basic_shapes_and_colours():
    svg = (f'<svg {NS} width="100" height="100">'
           '<rect x="0" y="0" width="50" height="50" fill="red"/>'
           '<circle cx="75" cy="25" r="20" fill="#00f"/>'
           '<ellipse cx="25" cy="75" rx="20" ry="10" style="fill:rgb(0,128,0)"/>'
           '<polygon points="60,60 95,60 95,95" fill="#ff0"/>'
           '<line x1="0" y1="99" x2="100" y2="99" stroke="black" stroke-width="2"/></svg>')
    image = img(svg, scale=1.0)
    assert near(image.getpixel((25, 25)), (255, 0, 0))
    assert near(image.getpixel((75, 25)), (0, 0, 255))
    assert near(image.getpixel((25, 75)), (0, 128, 0))
    assert near(image.getpixel((90, 70)), (255, 255, 0))
    assert near(image.getpixel((65, 90)), (255, 255, 255))   # outside the triangle: the paper
    assert image.getpixel((50, 99))[0] < 80


def test_opacity_and_none_and_current_colour():
    svg = (f'<svg {NS} width="40" height="20" color="#0000ff">'
           '<rect width="20" height="20" fill="red" fill-opacity="0.5"/>'
           '<rect x="20" width="20" height="20" fill="currentColor" stroke="none"/></svg>')
    image = img(svg, scale=1.0)
    assert near(image.getpixel((10, 10)), (255, 128, 128), 6)
    assert near(image.getpixel((30, 10)), (0, 0, 255))
    assert image.mode == "RGB"
    clear = Image.open(io.BytesIO(rasterise(svg, background=None)[0]))
    assert clear.mode == "RGBA"


def test_viewbox_scales_and_centres():
    svg = f'<svg {NS} viewBox="0 0 10 10" width="100" height="50"><rect width="10" height="10" fill="#f00"/></svg>'
    image = img(svg, scale=1.0)
    assert image.size == (100, 50)
    assert near(image.getpixel((50, 25)), (255, 0, 0))
    assert near(image.getpixel((10, 25)), (255, 255, 255))   # meet: centred, 25 px of paper each side
    assert near(image.getpixel((90, 25)), (255, 255, 255))
    assert img(svg, scale=2.0).size == (200, 100)
    assert img(svg, scale=2.0, max_side=50).size == (50, 25)


def test_transforms():
    svg = (f'<svg {NS} width="100" height="100">'
           '<g transform="translate(50,50)"><g transform="scale(2)"><rect width="10" height="10" fill="red"/></g></g>'
           '<rect transform="matrix(1 0 0 1 0 60)" width="10" height="10" fill="blue"/>'
           '<rect transform="rotate(45 20 20)" x="10" y="10" width="20" height="20" fill="green"/></svg>')
    image = img(svg, scale=1.0)
    assert near(image.getpixel((65, 65)), (255, 0, 0))
    assert near(image.getpixel((45, 45)), (255, 255, 255))
    assert near(image.getpixel((5, 65)), (0, 0, 255))
    assert near(image.getpixel((20, 20)), (0, 128, 0))
    assert near(image.getpixel((11, 11)), (255, 255, 255))   # the corner turned away
    assert near(image.getpixel((20, 7)), (0, 128, 0))         # ...and a tip of the diamond reaches up


def test_path_arcs_and_curves():
    svg = (f'<svg {NS} width="100" height="100">'
           '<path d="M10 50 A20 20 0 0 1 50 50 Z" fill="red"/>'           # upper half disc over 10..50
           '<path d="m60 90 q15 -40 30 0 z" fill="blue"/>'
           '<path d="M10 95 C10 70, 40 70, 40 95" fill="none" stroke="green" stroke-width="3"/></svg>')
    image = img(svg, scale=1.0)
    assert near(image.getpixel((30, 40)), (255, 0, 0))
    assert near(image.getpixel((30, 60)), (255, 255, 255))   # the lower half stays empty
    assert near(image.getpixel((75, 85)), (0, 0, 255))
    assert near(image.getpixel((75, 60)), (255, 255, 255))
    assert has_colour(image.crop((10, 70, 41, 96)), (0, 128, 0), 30)


def test_style_sheet_classes_and_variables():
    svg = (f'<svg {NS} class="pic" width="30" height="10"><style>'
           ':root{--a:#00ff00}.pic .b{fill:var(--a)} rect.c, #d{fill:var(--none, #0000ff)}'
           '@media (prefers-color-scheme:dark){.b{fill:#ff0000}} .x:hover{fill:red} rect[foo]{fill:red}</style>'
           '<rect class="b" width="10" height="10"/><rect class="c" x="10" width="10" height="10"/>'
           '<rect id="d" x="20" width="10" height="10" fill="red"/></svg>')
    image = img(svg, scale=1.0)
    assert near(image.getpixel((5, 5)), (0, 255, 0))
    assert near(image.getpixel((15, 5)), (0, 0, 255))
    assert near(image.getpixel((25, 5)), (0, 0, 255))   # the sheet beats a presentation attribute


def test_gradient_takes_its_first_stop():
    svg = (f'<svg {NS} viewBox="0 0 10 10"><defs><linearGradient id="g"><stop offset="0" stop-color="#f00"/>'
           '<stop offset="1" stop-color="#00f"/></linearGradient></defs><rect width="10" height="10" fill="url(#g)"/></svg>')
    image = img(svg)
    assert near(image.getpixel((image.size[0] // 2, image.size[1] // 2)), (255, 0, 0))


def test_korean_text_renders_dark_pixels_where_the_label_is():
    svg = (f'<svg {NS} width="200" height="60"><text x="100" y="40" font-size="24" text-anchor="middle" '
           'font-weight="bold" fill="#000">한글 라벨</text></svg>')
    image = img(svg, scale=1.0).convert("L")
    dark = [(x, y) for y in range(60) for x in range(200) if image.getpixel((x, y)) < 100]
    assert len(dark) > 150
    xs, ys = [p[0] for p in dark], [p[1] for p in dark]
    assert 30 < min(xs) < 100 < max(xs) < 170   # centred on x=100
    assert min(ys) >= 10 and max(ys) <= 46       # above the baseline at y=40


def test_a_diagram_renders_with_its_colours():
    picture = diagram_svg.render("mermaid", "flowchart LR\n A[시작] --> B{판단}\n B -->|예| C[끝]\n class B 강조",
                                 "light")
    image = img(picture.svg)
    assert image.size == (picture.width * 2, picture.height * 2)
    assert any(not near(p, (255, 255, 255), 30) for p in pixels(image))
    assert has_colour(image, (0xF9, 0xEC, 0xE8), 4)   # the accent box fill (--dg-acctint)
    assert has_colour(image, (0x2D, 0x31, 0x42), 30)  # ink: box lines and names


def test_refuses_doctype_and_entities():
    bomb = ('<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;">]>'
            f'<svg {NS}><text>&b;</text></svg>')
    with pytest.raises(SvgRasterError):
        rasterise(bomb)
    assert not can_rasterise(bomb)
    with pytest.raises(SvgRasterError):
        rasterise(f'<!doctype svg><svg {NS}/>')


def test_refuses_oversize_and_too_many_elements_and_bad_input():
    with pytest.raises(SvgRasterError):
        rasterise(f'<svg {NS}><desc>{"x" * (2 * 1024 * 1024 + 10)}</desc></svg>')
    with pytest.raises(SvgRasterError):
        rasterise(f'<svg {NS}>' + "<g/>" * 20_001 + "</svg>")
    with pytest.raises(SvgRasterError):
        rasterise("<html><body/></html>")
    with pytest.raises(SvgRasterError):
        rasterise("<svg")
    with pytest.raises(SvgRasterError):
        rasterise("")
    with pytest.raises(SvgRasterError):
        rasterise(f'<svg {NS} width="10" height="10"><path d="' + "L1 1" * 100_001 + '"/></svg>')
    assert can_rasterise(f'<svg {NS} width="10" height="10"/>')


def test_use_bombs_are_capped():
    defs = '<rect id="r0" x="-100" width="1" height="1"/>' + "".join(
        f'<g id="r{i}">' + f'<use href="#r{i - 1}"/>' * 10 + "</g>" for i in range(1, 8))
    with pytest.raises(SvgRasterError):
        rasterise(f'<svg {NS} width="10" height="10"><defs>{defs}</defs><use href="#r5"/></svg>')
    # the depth cap stops anything deeper silently
    assert can_rasterise(f'<svg {NS} width="10" height="10"><g id="a"><use href="#a"/></g></svg>')


def test_external_hrefs_are_never_fetched(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    monkeypatch.setattr(socket, "create_connection", fail)
    monkeypatch.setattr(socket.socket, "connect", fail)
    dot = io.BytesIO()
    Image.new("RGB", (4, 4), (255, 0, 0)).save(dot, "PNG")
    data = base64.b64encode(dot.getvalue()).decode()
    svg = (f'<svg {NS} xmlns:xlink="http://www.w3.org/1999/xlink" width="40" height="20">'
           '<style>@import url("http://example.invalid/a.css");</style>'
           '<image href="http://example.invalid/a.png" width="20" height="20"/>'
           '<image xlink:href="file:///etc/passwd" width="20" height="20"/>'
           f'<image href="data:image/png;base64,{data}" x="20" width="20" height="20"/>'
           '<use href="http://example.invalid/x.svg#a"/><script>alert(1)</script>'
           '<foreignObject width="40" height="20"><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject>'
           '</svg>')
    image = img(svg, scale=1.0)
    assert near(image.getpixel((5, 10)), (255, 255, 255))
    assert near(image.getpixel((30, 10)), (255, 0, 0))


def test_the_same_input_gives_the_same_bytes():
    picture = diagram_svg.render("mermaid", "flowchart TD\n A[하나] --> B[둘]", "light")
    assert rasterise(picture.svg)[0] == rasterise(picture.svg)[0]


def test_unknown_things_are_skipped_not_fatal():
    svg = (f'<svg {NS} width="20" height="20"><filter id="f"/><clipPath id="c"><rect width="1" height="1"/></clipPath>'
           '<animate attributeName="x"/><rect width="20" height="20" fill="bogus" stroke="#000" filter="url(#f)"/>'
           '<path d="M0 0 L 10 10 X 5 5"/></svg>')
    assert img(svg).size == (40, 40)
    assert svgraster.MAX_ELEMENTS == 20_000
