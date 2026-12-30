"""Local Word diagrams. Render only the app's validated scene language, never external image URLs."""
from __future__ import annotations

from xml.etree import ElementTree as ET

from . import diagram_svg, look, slide_plan, slide_preview, slide_theme, svgraster, wave_base


def standalone(picture):
    """Office reads SVG presentation attributes. CSS variables can otherwise paint a black box."""
    ns = "{http://www.w3.org/2000/svg}"
    root = ET.fromstring(picture.svg)
    for style in root.findall(ns + "style"):
        root.remove(style)
    palette = {**diagram_svg.TOKENS["light"], "paper": "#ffffff"}
    wave = picture.scene.kind == "wave"
    if wave:
        palette.update({f"s{i}": c for i, c in enumerate(look.series("light"), 1)})
    for node in root.iter():
        node.tag = node.tag.removeprefix(ns)
        key = node.attrib.pop("class", "").removeprefix("wv-" if wave else "dg-")
        rules = (wave_base.LOOKS if wave else diagram_svg.LOOKS).get(key, {})
        if "opacity" in rules:
            node.set("fill-opacity", str(rules["opacity"]))
        if "fill" in rules:
            node.set("fill", palette.get(rules["fill"], "none"))
        if "stroke" in rules:
            node.set("stroke", palette[rules["stroke"]])
            node.set("stroke-width", str(rules["sw"]))
        if "dash" in rules:
            node.set("stroke-dasharray", str(rules["dash"]))
        if "font" in rules:
            node.set("font-family", "Consolas, Malgun Gothic, sans-serif" if rules["font"] == "mono"
                     else "Malgun Gothic, Apple SD Gothic Neo, NanumGothic, sans-serif")
            node.set("font-size", str(rules["size"]))
            if rules.get("weight", 400) > 500:
                node.set("font-weight", "bold")
    root.set("xmlns", ns[1:-1])
    return ET.tostring(root, encoding="utf-8")


def render(lang, source):
    if lang not in diagram_svg.LANGS:
        return None
    try:
        picture = diagram_svg.render(lang, source, theme="light", paper="#ffffff", view=1120)
        if lang in ("wave", "mindmap"):
            # These scenes use paths and curves outside the slide writer's graph model.
            png, _, _ = svgraster.rasterise(standalone(picture).decode())
            return picture, png
        # Use the same checked scene for a scalable Word picture and its compatibility bitmap.
        factor = min(1 / 70, 14 / picture.width, 8 / picture.height)
        size = picture.width * factor, picture.height * factor
        palette = slide_theme.palette("light")
        ctx = {"p": palette, "mode": palette["mode"], "template": "light",
               "colours": slide_theme.diagram_colours("light"), "opts": {}}
        group = slide_plan.diagram_elements(picture.scene, (0, 0, *size), ctx, picture.scene.desc)
        png = slide_preview.render_png({"size": size, "palette": palette}, {"elements": [group]}, dpi=156)
    except (diagram_svg.DiagramError, ValueError, ArithmeticError, KeyError, OSError, IndexError):
        return None  # preserve the source, including unsupported or incomplete author diagrams
    return picture, png


def inline(number, label, width, height):
    """Word's inline graphic with separate PNG and SVG relationships. label is XML escaped by the caller."""
    cx, cy = round(width * 635), round(height * 635)  # twips to English Metric Units
    rel = number * 2 + 1
    return (f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0" '
            'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:asvg="http://schemas.microsoft.com/office/drawing/2016/SVG/main">'
            f'<wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{number}" name="그림 {number}" descr="{label}"/>'
            '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:pic><pic:nvPicPr><pic:cNvPr id="{number}" name="diagram-{number}"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="rId{rel}"><a:extLst><a:ext uri="{{96DAC541-7B7A-43D3-8B79-37D633B846F1}}">'
            f'<asvg:svgBlip r:embed="rId{rel + 1}"/></a:ext></a:extLst></a:blip><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>'
            '</wp:inline></w:drawing></w:r>')
