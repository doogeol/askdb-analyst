"""Checks for any .pptx without PowerPoint: is the package sound, and does every slide look right on paper.

Nobody opens the exported decks in Office here, so a deck is checked twice:

* ``validate_package(data)`` reads the zip with lxml and checks the Open Packaging rules PowerPoint is strict
  about (content types, relationships, ids, chart workbooks, notes, extents). A deck that fails here is one
  PowerPoint "repairs" or refuses.
* ``check_geometry(data, ...)`` reads the deck back with python-pptx and checks what a reader would see:
  shapes inside the slide, text not too small, text that fits its box (widths measured by
  askdb.slide_measure), readable contrast, no accidental overlaps, glued diagram connectors, alt text,
  reading order and text hidden under later shapes.
* ``inspect(data)`` lists every slide and shape (kind, bounds, text, font sizes) for tests and reports.

Every function is pure: bytes in, a list out. An empty problem list means the deck passed. Messages name the
slide (1-based) and the shape, e.g. ``slide 3: shape 'Table 4' extends past the right edge by 0.12 in``.

Shape-name conventions the checks understand (set by the writer, harmless elsewhere):
``bg:``  a background, band or card meant to sit under other shapes (overlaps allowed);
``dg:``  a diagram part; a diagram is one group named ``dg:...`` (diagram text minimum, glue, alt text);
``foot:`` / ``note:`` / ``caption:`` / ``cap:``  small print (note text minimum; a caption may overlap its picture);
a connector whose name contains ``free`` may stay unglued.

Units: EMU inside (914,400 per inch, 12,700 per point), inches and points in messages.
"""
from __future__ import annotations

import colorsys
import io
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Iterable
from urllib.parse import unquote

from lxml import etree

EMU_IN = 914400
EMU_PT = 12700
TOL_EMU = 9144                      # 0.01 in
INT32 = 2 ** 31 - 1

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
}
_R_PREFIX = "{%s}" % NS["r"]


def _q(tag: str) -> str:
    prefix, local = tag.split(":")
    return "{%s}%s" % (NS[prefix], local)


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _inch(emu: float) -> str:
    return f"{emu / EMU_IN:.2f}"


def _excerpt(text: str, most: int = 30) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= most else text[: most - 1] + "…"


# ======================================================================================================
# Package checks (lxml on the zip)
# ======================================================================================================

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
_GUID = re.compile(r"\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}")
_INT = re.compile(r"-?\d+")
_FILE_NAME = re.compile(r"[\w\-. ]+\.(?:png|jpe?g|gif|bmp|tiff?|emf|wmf|svg|webp)", re.I)
# The schema order of a:ln children: fill, dash, join, head end, tail end, extLst.
_LN_ORDER = {"noFill": 0, "solidFill": 0, "gradFill": 0, "pattFill": 0, "prstDash": 1, "custDash": 1,
             "round": 2, "bevel": 2, "miter": 2, "headEnd": 3, "tailEnd": 4, "extLst": 5}
_SLIDE_ROOTS = {"sld", "sldLayout", "sldMaster", "notes", "notesMaster", "handoutMaster"}


@dataclass
class _Rel:
    rid: str
    type: str
    target: str | None          # the resolved part name; None when external
    raw: str


@dataclass
class _Package:
    zf: zipfile.ZipFile
    parts: list[str]                                  # member names in zip order, no directories
    lower: dict[str, str]                             # lower-cased name -> name (OPC names ignore case)
    trees: dict[str, etree._Element] = field(default_factory=dict)
    rels: dict[str, dict[str, _Rel]] = field(default_factory=dict)   # source part ("" = package) -> rels

    def exists(self, name: str | None) -> bool:
        return name is not None and name.lower() in self.lower

    def real(self, name: str) -> str:
        return self.lower.get(name.lower(), name)

    def root(self, name: str):
        return self.trees.get(self.real(name))


def _rels_source(rels_name: str) -> str:
    """'ppt/slides/_rels/slide1.xml.rels' -> 'ppt/slides/slide1.xml'; '_rels/.rels' -> '' (the package)."""
    folder, base = posixpath.split(rels_name)
    parent = posixpath.dirname(folder)
    return posixpath.join(parent, base[: -len(".rels")]) if base != ".rels" else parent


def _resolve(source: str, target: str) -> str:
    target = unquote(target.split("#", 1)[0])
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(posixpath.dirname(source), target))


def validate_package(data: bytes) -> list[str]:
    """Problems with the zip/OPC structure of a .pptx; an empty list when it is sound."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        return [f"package: not a valid zip file ({exc})"]
    problems: list[str] = []
    with zf:
        names = [info.filename for info in zf.infolist()]
        seen: set[str] = set()
        for name in names:
            if name.lower() in seen:
                problems.append(f"package: duplicate zip member {name!r}")
            seen.add(name.lower())
        parts = [n for n in dict.fromkeys(names) if not n.endswith("/")]
        pkg = _Package(zf, parts, {n.lower(): n for n in parts})
        for name in parts:
            if name.lower().endswith((".xml", ".rels")):
                try:
                    pkg.trees[name] = etree.fromstring(zf.read(name), _PARSER)
                except (etree.XMLSyntaxError, ValueError) as exc:
                    problems.append(f"{name}: not well-formed XML ({exc})")
                except (zipfile.BadZipFile, OSError, EOFError) as exc:
                    problems.append(f"{name}: cannot be read from the zip ({exc})")
        problems += _check_content_types(pkg)
        problems += _check_relationships(pkg)
        problems += _check_presentation_ids(pkg)
        for name in parts:
            tree = pkg.trees.get(name)
            if tree is None or name.endswith(".rels"):
                continue
            root = _local(tree.tag)
            if root in _SLIDE_ROOTS and tree.tag.startswith("{%s}" % NS["p"]):
                problems += _check_shape_ids(name, tree)
            if root == "notes":
                problems += _check_notes(pkg, name)
            if tree.tag == _q("c:chartSpace"):
                problems += _check_chart(pkg, name, tree)
            problems += _check_drawing_values(name, tree)
        core = next((r.target for r in pkg.rels.get("", {}).values() if r.type.endswith("/core-properties")), None)
        if core and pkg.exists(core) and pkg.root(core) is None and not any(core in p for p in problems):
            problems.append(f"{core}: core properties are not well-formed XML")
    return problems


def _check_content_types(pkg: _Package) -> list[str]:
    tree = pkg.trees.get("[Content_Types].xml")
    if tree is None:
        return ["package: [Content_Types].xml is missing or unreadable"]
    defaults = {el.get("Extension", "").lower(): el.get("ContentType", "") for el in tree.findall(_q("ct:Default"))}
    overrides = {}
    for el in tree.findall(_q("ct:Override")):
        overrides[el.get("PartName", "").lstrip("/").lower()] = (el.get("PartName", ""), el.get("ContentType", ""))
    out = [f"[Content_Types].xml: Override {raw!r} points to a part that does not exist"
           for low, (raw, _) in overrides.items() if low not in pkg.lower]
    for name in pkg.parts:
        if name == "[Content_Types].xml":
            continue
        base = posixpath.basename(name)
        ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
        if name.lower() in overrides:
            ctype, by_default = overrides[name.lower()][1], False
        elif ext in defaults:
            ctype, by_default = defaults[ext], True
        else:
            out.append(f"{name}: no content type (neither a Default for '.{ext}' nor an Override)")
            continue
        # A known part must carry its own content type: a slide typed by the generic xml Default is unreadable.
        tree_el = pkg.trees.get(name)
        expected = _EXPECTED_TYPES.get(tree_el.tag) if tree_el is not None else None
        if expected and not ctype.endswith(expected):
            what = _local(tree_el.tag)
            out.append(f"{name}: no content type for a {what} part (it falls back to {ctype!r})" if by_default
                       else f"{name}: content type {ctype!r} does not fit a {what} part")
    return out


_PML = "application/vnd.openxmlformats-officedocument.presentationml."
_EXPECTED_TYPES = {
    _q("p:sld"): _PML + "slide+xml",
    _q("p:sldLayout"): _PML + "slideLayout+xml",
    _q("p:sldMaster"): _PML + "slideMaster+xml",
    _q("p:notes"): _PML + "notesSlide+xml",
    _q("p:notesMaster"): _PML + "notesMaster+xml",
    _q("p:handoutMaster"): _PML + "handoutMaster+xml",
    _q("p:presentation"): ".main+xml",
    _q("p:presProps"): _PML + "presProps+xml",
    _q("p:viewPr"): _PML + "viewProps+xml",
    _q("a:theme"): "application/vnd.openxmlformats-officedocument.theme+xml",
    _q("c:chartSpace"): "application/vnd.openxmlformats-officedocument.drawingml.chart+xml",
    "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}coreProperties":
        "application/vnd.openxmlformats-package.core-properties+xml",
}


def _check_relationships(pkg: _Package) -> list[str]:
    out: list[str] = []
    for name in pkg.parts:
        if not name.endswith(".rels") or "_rels/" not in name:
            continue
        source = _rels_source(name)
        if source and not pkg.exists(source):
            out.append(f"{name}: relationships of a part that does not exist ({source})")
        tree = pkg.trees.get(name)
        if tree is None:
            continue
        rels: dict[str, _Rel] = {}
        for el in tree.findall(_q("pr:Relationship")):
            rid, typ, raw = el.get("Id", ""), el.get("Type", ""), el.get("Target", "")
            if rid in rels:
                out.append(f"{name}: duplicate relationship id {rid!r}")
            if el.get("TargetMode") == "External":
                rels[rid] = _Rel(rid, typ, None, raw)
                continue
            target = _resolve(source, raw)
            rels[rid] = _Rel(rid, typ, target, raw)
            if target.startswith(".."):
                out.append(f"{name}: relationship {rid} target {raw!r} is outside the package")
            elif not pkg.exists(target):
                out.append(f"{name}: relationship {rid} target {raw!r} ({target}) does not exist")
        pkg.rels[pkg.real(source) if source else ""] = rels
    # Every r:id / r:embed / r:link / r:pict ... inside a part must be one of that part's relationships.
    for name, tree in pkg.trees.items():
        if name.endswith(".rels") or name == "[Content_Types].xml":
            continue
        own = pkg.rels.get(name, {})
        missing: list[str] = []
        for el in tree.iter():
            for attr, value in el.attrib.items():
                if attr.startswith(_R_PREFIX) and value and value not in own and value not in missing:
                    missing.append(value)
                    out.append(f"{name}: {_local(el.tag)} refers to r:{_local(attr)}={value!r}, "
                               f"which is not in its relationships")
    return out


def _check_presentation_ids(pkg: _Package) -> list[str]:
    main = next((r.target for r in pkg.rels.get("", {}).values() if r.type.endswith("/officeDocument")), None)
    if not main:
        return ["package: no officeDocument relationship (no presentation part)"]
    tree = pkg.root(main)
    if tree is None:
        return [] if pkg.exists(main) else [f"package: presentation part {main} is missing"]
    out: list[str] = []
    slide_ids: set[int] = set()
    for el in tree.iterfind("p:sldIdLst/p:sldId", NS):
        raw = el.get("id", "")
        if not _INT.fullmatch(raw) or not 256 <= int(raw) < 2147483648:
            out.append(f"{main}: slide id {raw!r} is not between 256 and 2147483647")
        elif int(raw) in slide_ids:
            out.append(f"{main}: duplicate slide id {raw}")
        else:
            slide_ids.add(int(raw))
    big: set[int] = set()

    def take(raw: str, where: str, what: str):
        if not _INT.fullmatch(raw or "") or not 2147483648 <= int(raw) <= 4294967295:
            out.append(f"{where}: {what} id {raw!r} is not between 2147483648 and 4294967295")
        elif int(raw) in big:
            out.append(f"{where}: {what} id {raw} repeats a master or layout id")
        else:
            big.add(int(raw))

    rels = pkg.rels.get(pkg.real(main), {})
    for el in tree.iterfind("p:sldMasterIdLst/p:sldMasterId", NS):
        take(el.get("id", ""), main, "slide master")
        rel = rels.get(el.get(_R_PREFIX + "id", ""))
        master = pkg.root(rel.target) if rel and rel.target else None
        if master is not None:
            for lay in master.iterfind("p:sldLayoutIdLst/p:sldLayoutId", NS):
                take(lay.get("id", ""), pkg.real(rel.target), "slide layout")
    return out


def _check_shape_ids(name: str, tree) -> list[str]:
    tree_el = tree.find("p:cSld/p:spTree", NS)
    if tree_el is None:
        return []
    out, ids = [], set()
    for el in tree_el.iter(_q("p:cNvPr")):
        raw = el.get("id", "")
        if raw in ids:
            out.append(f"{name}: duplicate shape id {raw} ('{el.get('name', '')}')")
        ids.add(raw)
    for tag in ("a:stCxn", "a:endCxn"):
        for el in tree_el.iter(_q(tag)):
            if el.get("id", "") not in ids:
                out.append(f"{name}: connector {_local(el.tag)} refers to shape id {el.get('id')!r}, "
                           f"which is not on this slide")
    return out


def _check_notes(pkg: _Package, name: str) -> list[str]:
    rels = pkg.rels.get(name, {})
    slide = next((r.target for r in rels.values() if r.type.endswith("/slide")), None)
    if not slide or not pkg.exists(slide):
        return [f"{name}: notes slide has no relationship to an existing slide"]
    back = pkg.rels.get(pkg.real(slide), {})
    if not any(r.type.endswith("/notesSlide") and r.target and r.target.lower() == name.lower()
               for r in back.values()):
        return [f"{name}: its slide {slide} does not relate back to it"]
    return []


def _check_chart(pkg: _Package, name: str, tree) -> list[str]:
    ext = tree.find(_q("c:externalData"))
    if ext is None:
        return [f"{name}: chart has no c:externalData (no embedded workbook to edit the data)"]
    rel = pkg.rels.get(name, {}).get(ext.get(_R_PREFIX + "id", ""))
    if rel is None:
        return [f"{name}: c:externalData r:id does not resolve"]
    if rel.target is None or not pkg.exists(rel.target):
        return [f"{name}: chart workbook {rel.raw!r} is missing"]
    try:
        blob = pkg.zf.read(pkg.real(rel.target))
        with zipfile.ZipFile(io.BytesIO(blob)) as book:
            bad = book.testzip()
        if bad:
            return [f"{name}: chart workbook {rel.target} has a damaged member {bad!r}"]
    except (zipfile.BadZipFile, OSError, EOFError, ValueError):
        return [f"{name}: chart workbook {rel.target} is not a valid zip"]
    return []


def _check_drawing_values(name: str, tree) -> list[str]:
    """Offsets/extents integral and in range, a:ln children in order, table style ids as GUIDs."""
    out: list[str] = []
    a = "{%s}" % NS["a"]
    for el in tree.iter():
        tag = el.tag
        if not isinstance(tag, str) or not tag.startswith(a):
            continue
        local = tag[len(a):]
        if local in ("ext", "chExt") and "cx" in el.attrib:
            for key in ("cx", "cy"):
                raw = el.get(key, "")
                if not _INT.fullmatch(raw) or not 0 <= int(raw) <= INT32:
                    out.append(f"{name}: a:{local} {key}={raw!r} is not a non-negative integer in range")
        elif local in ("off", "chOff"):
            for key in ("x", "y"):
                raw = el.get(key, "")
                if not _INT.fullmatch(raw) or abs(int(raw)) > INT32:
                    out.append(f"{name}: a:{local} {key}={raw!r} is not an integer in range")
        elif local == "ln":
            last = -1
            for child in el:
                rank = _LN_ORDER.get(_local(child.tag))
                if rank is None:
                    continue
                if rank < last:
                    out.append(f"{name}: a:ln child a:{_local(child.tag)} is out of schema order")
                    break
                last = rank
        elif local == "tableStyleId":
            if not _GUID.fullmatch((el.text or "").strip()):
                out.append(f"{name}: a:tableStyleId {el.text!r} is not a GUID")
    return out


# ======================================================================================================
# Reading the deck back (python-pptx): shapes, absolute boxes, text styles, colours
# ======================================================================================================

def _open(data: bytes):
    from pptx import Presentation

    return Presentation(io.BytesIO(data))


@dataclass
class _Item:
    """One shape on a slide, groups included, with its box in slide coordinates (EMU)."""
    shape: object
    el: object
    name: str
    kind: str
    box: tuple[float, float, float, float] | None      # x, y, w, h
    scale: tuple[float, float]                         # group scale applied to this shape
    order: int                                         # drawing order on the slide (document order)
    depth: int                                         # 0 = top level
    groups: tuple                                      # enclosing group items, outermost first

    @property
    def in_dg(self) -> bool:
        return any(g.name.startswith("dg:") for g in self.groups)

    def label(self) -> str:
        return f"'{self.name}'" + (f" (in group '{self.groups[-1].name}')" if self.groups else "")


def _kind(shape) -> str:
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.shapes.connector import Connector
    from pptx.shapes.graphfrm import GraphicFrame
    from pptx.shapes.group import GroupShape
    from pptx.shapes.picture import Picture

    if isinstance(shape, GroupShape):
        return "group"
    if isinstance(shape, Connector):
        return "connector"
    if isinstance(shape, GraphicFrame):
        return "table" if shape.has_table else "chart" if shape.has_chart else "graphicframe"
    if isinstance(shape, Picture) or _local(shape._element.tag) == "pic":
        return "picture"
    if shape.is_placeholder:
        return "placeholder"
    try:
        if shape.shape_type == MSO_SHAPE_TYPE.TEXT_BOX:
            return "textbox"
    except NotImplementedError:
        pass
    return "autoshape"


def _rotated(x, y, w, h, rot: float):
    """The axis-aligned bounding box of a box turned `rot` degrees about its centre."""
    import math

    rot = rot % 180
    if not rot:
        return x, y, w, h
    t = math.radians(rot)
    nw = abs(w * math.cos(t)) + abs(h * math.sin(t))
    nh = abs(w * math.sin(t)) + abs(h * math.cos(t))
    cx, cy = x + w / 2, y + h / 2
    return cx - nw / 2, cy - nh / 2, nw, nh


def _walk(shapes, tf, depth, groups, out: list[_Item]):
    """Flatten a shape tree. `tf` = (sx, sy, tx, ty) maps a shape's own coordinates to slide EMU."""
    sx, sy, tx, ty = tf
    for shape in shapes:
        kind = _kind(shape)
        try:
            left, top, width, height = shape.left, shape.top, shape.width, shape.height
        except Exception:      # a placeholder whose base has no geometry either
            left = top = width = height = None
        box = None
        if None not in (left, top, width, height):
            box = (left * sx + tx, top * sy + ty, width * sx, height * sy)
            try:
                rot = float(shape.rotation or 0)
            except Exception:
                rot = 0.0
            box = _rotated(*box, rot)
        item = _Item(shape, shape._element, shape.name or "", kind, box, (sx, sy), len(out), depth, groups)
        out.append(item)
        if kind == "group":
            _walk(shape.shapes, _child_transform(shape._element, tf), depth + 1, groups + (item,), out)


def _child_transform(group_el, tf):
    """Compose the parent transform with the group's a:chOff/a:chExt -> a:off/a:ext mapping:
    x_parent = off.x + (x_child - chOff.x) * ext.cx / chExt.cx (and the same for y)."""
    sx, sy, tx, ty = tf
    xfrm = group_el.find("p:grpSpPr/a:xfrm", NS)
    if xfrm is None:
        return tf
    off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
    choff, chext = xfrm.find("a:chOff", NS), xfrm.find("a:chExt", NS)
    if off is None or ext is None:
        return tf
    ox, oy = int(off.get("x", 0)), int(off.get("y", 0))
    cx, cy = int(ext.get("cx", 0)), int(ext.get("cy", 0))
    if choff is None or chext is None:
        return tf          # no child frame: the children use the parent's coordinates
    cox, coy = int(choff.get("x", 0)), int(choff.get("y", 0))
    ccx, ccy = int(chext.get("cx", 0)), int(chext.get("cy", 0))
    kx = cx / ccx if ccx else 1.0
    ky = cy / ccy if ccy else 1.0
    return (kx * sx, ky * sy, (ox - cox * kx) * sx + tx, (oy - coy * ky) * sy + ty)


def _items(slide) -> list[_Item]:
    out: list[_Item] = []
    _walk(slide.shapes, (1.0, 1.0, 0.0, 0.0), 0, (), out)
    return out


# --- colours -------------------------------------------------------------------------------------------

_COLOR_TAGS = {"srgbClr", "schemeClr", "sysClr", "prstClr", "scrgbClr", "hslClr"}
_PRESET = {"white": "FFFFFF", "black": "000000", "red": "FF0000", "green": "008000", "blue": "0000FF",
           "yellow": "FFFF00", "gray": "808080", "grey": "808080"}


class _Theme:
    """Theme colours of one slide master, through its p:clrMap (bg1 -> lt1, tx1 -> dk1, ...)."""

    def __init__(self, master):
        self.scheme: dict[str, str] = {}
        self.map: dict[str, str] = {}
        from pptx.opc.constants import RELATIONSHIP_TYPE as RT

        try:
            blob = master.part.part_related_by(RT.THEME).blob
            theme = etree.fromstring(blob, _PARSER)
            scheme = theme.find("a:themeElements/a:clrScheme", NS)
            for slot in scheme if scheme is not None else ():
                hexed = self._plain(slot)
                if hexed:
                    self.scheme[_local(slot.tag)] = hexed
        except Exception:
            pass
        clrmap = master._element.find(_q("p:clrMap"))
        if clrmap is not None:
            self.map = dict(clrmap.attrib)

    @staticmethod
    def _plain(slot) -> str | None:
        for child in slot:
            local = _local(child.tag)
            if local == "srgbClr":
                return child.get("val", "").upper() or None
            if local == "sysClr":
                return (child.get("lastClr") or "").upper() or None
        return None

    def color(self, container, ph: str | None = None) -> tuple[str | None, float]:
        """(RRGGBB or None, alpha 0..1) of the first colour element inside `container` (a:solidFill, a:fontRef,
        p:bgRef, ...). None when there is no colour or it cannot be resolved."""
        if container is None:
            return None, 1.0
        el = next((c for c in container if _local(c.tag) in _COLOR_TAGS), None)
        if el is None:
            return None, 1.0
        local, base = _local(el.tag), None
        if local == "srgbClr":
            base = el.get("val")
        elif local == "sysClr":
            base = el.get("lastClr")
        elif local == "prstClr":
            base = _PRESET.get(el.get("val", ""))
        elif local == "schemeClr":
            val = el.get("val", "")
            if val == "phClr":
                base = ph
            else:
                base = self.scheme.get(self.map.get(val, val))
        elif local == "scrgbClr":
            try:
                base = "".join(f"{round(min(1, max(0, int(el.get(k, 0)) / 100000)) * 255):02X}" for k in "rgb")
            except ValueError:
                base = None
        if not base or not re.fullmatch(r"[0-9A-Fa-f]{6}", base):
            return None, 1.0
        return _apply_mods(base.upper(), el)


def _apply_mods(hexed: str, el) -> tuple[str, float]:
    r, g, b = (int(hexed[i:i + 2], 16) / 255 for i in (0, 2, 4))
    alpha = 1.0
    mods = {_local(m.tag): int(m.get("val", "100000")) / 100000 for m in el if _local(m.tag)}
    if "shade" in mods:
        r, g, b = (v * mods["shade"] for v in (r, g, b))
    if "tint" in mods:
        r, g, b = (v + (1 - v) * (1 - mods["tint"]) for v in (r, g, b))
    if "lumMod" in mods or "lumOff" in mods:
        h, l, s = colorsys.rgb_to_hls(r, g, b)
        l = min(1.0, max(0.0, l * mods.get("lumMod", 1.0) + mods.get("lumOff", 0.0)))
        r, g, b = colorsys.hls_to_rgb(h, l, s)
    if "alpha" in mods:
        alpha = mods["alpha"]
    return "".join(f"{round(min(1, max(0, v)) * 255):02X}" for v in (r, g, b)), alpha


_SOLID, _NONE, _UNKNOWN = "solid", "none", "unknown"


def _fill(item: _Item, theme: _Theme) -> tuple[str, str | None]:
    """How a shape paints its area: (solid, RRGGBB) / (none, None) / (unknown, None) for pictures, gradients,
    translucent fills."""
    if item.kind == "picture":
        return _UNKNOWN, None
    if item.kind in ("group", "connector", "chart", "table", "graphicframe"):
        return _NONE, None
    sppr = item.el.find(_q("p:spPr"))
    if sppr is not None:
        for child in sppr:
            local = _local(child.tag)
            if local == "solidFill":
                hexed, alpha = theme.color(child)
                return (_SOLID, hexed) if hexed and alpha >= .999 else (_UNKNOWN, None)
            if local == "noFill":
                return _NONE, None
            if local in ("gradFill", "blipFill", "pattFill", "grpFill"):
                return _UNKNOWN, None
    ref = item.el.find("p:style/a:fillRef", NS)
    if ref is not None and ref.get("idx", "0") not in ("0", ""):
        hexed, alpha = theme.color(ref)
        return (_SOLID, hexed) if hexed and alpha >= .999 else (_UNKNOWN, None)
    return _NONE, None


def _slide_background(slide, theme: _Theme) -> str | None:
    """The solid background colour of a slide (else its layout, else its master); None for pictures/gradients."""
    layout = slide.slide_layout
    for owner in (slide, layout, layout.slide_master):
        bg = owner._element.find("p:cSld/p:bg", NS)
        if bg is None:
            continue
        bgpr = bg.find(_q("p:bgPr"))
        if bgpr is not None:
            solid = bgpr.find(_q("a:solidFill"))
            if solid is None:
                return None
            hexed, alpha = theme.color(solid)
            return hexed if alpha >= .999 else None
        ref = bg.find(_q("p:bgRef"))
        if ref is not None:
            return theme.color(ref)[0]
    return "FFFFFF"


# --- text styles --------------------------------------------------------------------------------------

_TITLE_TYPES = {"title", "ctrTitle"}
_BODY_TYPES = {"body", "subTitle", "obj", "chart", "tbl", "clipArt", "dgm", "media", "pic"}
_NOTE_TYPES = {"dt", "ftr", "sldNum"}
_NOTE_PREFIXES = ("foot:", "note:", "caption:", "cap:")
_MONO_FACES = ("consolas", "menlo", "courier", "mono", "d2coding")


def _ph(el) -> tuple[str, str] | None:
    """(type, idx) of a placeholder shape element, or None."""
    ph = el.find("./*/p:nvPr/p:ph", NS)
    if ph is None:
        return None
    return ph.get("type", "obj"), ph.get("idx", "0")


class _Styles:
    """Resolves inherited text properties: shape lstStyle -> layout placeholder -> master placeholder ->
    master text styles for placeholders; shape lstStyle -> presentation defaultTextStyle for other shapes."""

    def __init__(self, prs):
        self.default = prs.part._element.find(_q("p:defaultTextStyle"))
        self.themes: dict[int, _Theme] = {}
        self._chains: dict[tuple, list] = {}

    def theme(self, master) -> _Theme:
        key = id(master.part)
        if key not in self.themes:
            self.themes[key] = _Theme(master)
        return self.themes[key]

    @staticmethod
    def _find_ph(tree_owner, typ: str, idx: str | None):
        spTree = tree_owner._element.find("p:cSld/p:spTree", NS)
        by_type = None
        for sp in spTree.iter(_q("p:sp")) if spTree is not None else ():
            got = _ph(sp)
            if not got:
                continue
            if idx is not None and got[1] == idx:
                return sp
            if by_type is None and got[0] == typ:
                by_type = sp
        return by_type

    def chain(self, item: _Item, slide) -> list:
        """lstStyle-like elements (each with a:lvlNpPr children), nearest first."""
        own = item.el.find("p:txBody/a:lstStyle", NS)
        ph = _ph(item.el) if item.depth == 0 else None
        if not ph:
            return [own, self.default]
        typ, idx = ph
        layout = slide.slide_layout
        key = (id(layout.part), typ, idx)
        if key not in self._chains:
            master = layout.slide_master
            lph = self._find_ph(layout, typ, idx)
            base = "title" if typ in _TITLE_TYPES else "body" if typ in _BODY_TYPES else typ
            mph = self._find_ph(master, base, None)
            styles = master._element.find(_q("p:txStyles"))
            which = "titleStyle" if typ in _TITLE_TYPES else "bodyStyle" if typ in _BODY_TYPES else "otherStyle"
            self._chains[key] = [
                lph.find("p:txBody/a:lstStyle", NS) if lph is not None else None,
                mph.find("p:txBody/a:lstStyle", NS) if mph is not None else None,
                styles.find(_q("p:" + which)) if styles is not None else None,
            ]
        return [own] + self._chains[key]


def _levels(chain: Iterable, level: int):
    for el in chain:
        if el is None:
            continue
        lvl = el.find(_q(f"a:lvl{level + 1}pPr"))
        if lvl is not None:
            yield lvl
        d = el.find(_q("a:defPPr"))
        if d is not None:
            yield d


def _ppr_lookup(ppr, levels: list, path: str):
    """The first element at `path` under the paragraph's own a:pPr, then the inherited level styles."""
    for el in ([ppr] if ppr is not None else []) + levels:
        got = el.find(path, NS)
        if got is not None:
            return got
    return None


def _spacing(el, size: float, default: float = 0.0) -> float:
    """Points of an a:spcBef/a:spcAft element (spcPts in 1/100 pt, spcPct of the size)."""
    if el is None:
        return default
    pts = el.find(_q("a:spcPts"))
    if pts is not None:
        return int(pts.get("val", 0)) / 100
    pct = el.find(_q("a:spcPct"))
    if pct is not None:
        return int(pct.get("val", 0)) / 100000 * size
    return default


@dataclass
class _Run:
    text: str
    size: float                      # points, after normAutofit scaling
    bold: bool
    mono: bool
    color: str | None


@dataclass
class _Para:
    text: str
    runs: list[_Run]
    size: float
    bold: bool
    mono: bool
    line_pt: float | None            # exact line height in points, or None for a multiple
    line_mult: float
    before: float
    after: float
    indent_pt: float


def _paragraphs(txbody, chain: list, theme: _Theme, color_chain: list, scale: float, spacing_cut: float,
                default_size: float = 18.0) -> list[_Para]:
    """The paragraphs of an a:txBody with their runs' sizes and colours resolved through `chain`."""
    out: list[_Para] = []
    for p in txbody.findall(_q("a:p")):
        ppr = p.find(_q("a:pPr"))
        level = int(ppr.get("lvl", 0)) if ppr is not None else 0
        levels = list(_levels(chain, level))

        def inherited(attr: str, rpr):
            if rpr is not None and rpr.get(attr) is not None:
                return rpr.get(attr)
            for lvl in levels:
                d = lvl.find(_q("a:defRPr"))
                if d is not None and d.get(attr) is not None:
                    return d.get(attr)
            return None

        def run_color(rpr):
            if rpr is not None and rpr.find(_q("a:solidFill")) is not None:
                return theme.color(rpr.find(_q("a:solidFill")))[0]
            for src in color_chain:
                if src is None:
                    continue
                if src.tag == _q("a:fontRef"):
                    hexed = theme.color(src)[0]
                    if hexed:
                        return hexed
                    continue
                for lvl in _levels([src], level):
                    fill = lvl.find("a:defRPr/a:solidFill", NS)
                    if fill is not None:
                        return theme.color(fill)[0]
            return None

        runs: list[_Run] = []
        text = ""
        for child in p:
            local = _local(child.tag)
            if local in ("r", "fld"):
                rpr = child.find(_q("a:rPr"))
                sz = inherited("sz", rpr)
                size = (int(sz) / 100 if sz else default_size) * scale
                bold = inherited("b", rpr) in ("1", "true")
                latin = rpr.find(_q("a:latin")) if rpr is not None else None
                face = (latin.get("typeface", "") if latin is not None else "").lower()
                t = child.findtext(_q("a:t")) or ""
                runs.append(_Run(t, size, bold, any(m in face for m in _MONO_FACES), run_color(rpr)))
                text += t
            elif local == "br":
                text += "\n"
        if runs:
            size = max(r.size for r in runs)
        else:
            end = p.find(_q("a:endParaRPr"))
            sz = inherited("sz", end)
            size = (int(sz) / 100 if sz else default_size) * scale
        ln = _ppr_lookup(ppr, levels, "a:lnSpc")
        line_pt, mult = None, 1.0
        if ln is not None:
            pts, pct = ln.find(_q("a:spcPts")), ln.find(_q("a:spcPct"))
            if pts is not None:
                line_pt = int(pts.get("val", 0)) / 100
            elif pct is not None:
                mult = int(pct.get("val", 100000)) / 100000
        mult = max(0.1, mult - spacing_cut)
        marl = ppr.get("marL") if ppr is not None and ppr.get("marL") is not None else None
        if marl is None:
            for lvl in levels:
                if lvl.get("marL") is not None:
                    marl = lvl.get("marL")
                    break
        out.append(_Para(text, runs, size, any(r.bold for r in runs), any(r.mono for r in runs), line_pt, mult,
                         _spacing(_ppr_lookup(ppr, levels, "a:spcBef"), size),
                         _spacing(_ppr_lookup(ppr, levels, "a:spcAft"), size),
                         int(marl or 0) / EMU_PT))
    return out


def _text_height_pt(paras: list[_Para], width_pt: float) -> float:
    """Points of wrapped text: lines x size x 1.2 x spacing, plus the space between paragraphs."""
    from . import slide_measure

    total = 0.0
    for i, para in enumerate(paras):
        lines = len(slide_measure.wrap(para.text, max(1.0, width_pt - para.indent_pt), para.size,
                                       para.bold, para.mono))
        line = para.line_pt if para.line_pt is not None else para.size * slide_measure.LINE * para.line_mult
        total += lines * line
        if i:
            total += para.before
        if i < len(paras) - 1:
            total += para.after
    return total


@dataclass
class _Frame:
    """A text area to check: a shape's text frame or one table cell."""
    item: _Item
    where: str                       # how messages name it
    paras: list[_Para]
    box: tuple[float, float, float, float] | None    # slide EMU
    insets: tuple[float, float, float, float]        # l, t, r, b in EMU (already scaled)
    wrap: bool
    fill: tuple[str, str | None]     # own fill (cell fill for tables)
    min_pt: float


def _insets(el, defaults=(91440, 45720, 91440, 45720), names=("lIns", "tIns", "rIns", "bIns")):
    if el is None:
        return defaults
    return tuple(int(el.get(n)) if el.get(n) is not None else d for n, d in zip(names, defaults))


def _frames(item: _Item, slide, styles: _Styles, theme: _Theme, mins: tuple[float, float, float]) -> list[_Frame]:
    """Text frames of one shape (one per table cell for tables)."""
    body_min, note_min, dg_min = mins
    names = [item.name] + [g.name for g in item.groups]
    ph = _ph(item.el) if item.depth == 0 else None
    if any(n.startswith("dg:") for n in names):
        min_pt = dg_min
    elif (ph and ph[0] in _NOTE_TYPES) or any(n.startswith(_NOTE_PREFIXES) for n in names):
        min_pt = note_min
    else:
        min_pt = body_min
    sx, sy = item.scale
    out: list[_Frame] = []
    if item.kind == "table":
        tbl = item.shape.table
        styled = item.el.find(".//a:tblPr/a:tableStyleId", NS) is not None
        widths = [c.width for c in tbl.columns]
        heights = [r.height for r in tbl.rows]
        x0, y0 = (item.box or (0, 0, 0, 0))[:2]
        y = y0
        for ri, row in enumerate(tbl.rows):
            x = x0
            for ci, cell in enumerate(row.cells):
                w = widths[ci] * sx
                if cell.is_spanned:
                    x += w
                    continue
                span_w = sum(widths[ci:ci + cell.span_width]) * sx
                span_h = sum(heights[ri:ri + cell.span_height]) * sy
                tc = cell._tc
                txbody = tc.find(_q("a:txBody"))
                tcpr = tc.find(_q("a:tcPr"))
                own = txbody.find(_q("a:lstStyle")) if txbody is not None else None
                chain = [own, styles.default]
                color_chain = [own] if styled else [own, styles.default]
                paras = _paragraphs(txbody, chain, theme, color_chain, 1.0, 0.0) if txbody is not None else []
                fill = (_NONE, None) if not styled else (_UNKNOWN, None)
                if tcpr is not None:
                    solid = tcpr.find(_q("a:solidFill"))
                    if solid is not None:
                        hexed, alpha = theme.color(solid)
                        fill = (_SOLID, hexed) if hexed and alpha >= .999 else (_UNKNOWN, None)
                    elif tcpr.find(_q("a:noFill")) is not None:
                        fill = (_NONE, None)
                    elif any(tcpr.find(_q(t)) is not None for t in ("a:gradFill", "a:blipFill", "a:pattFill")):
                        fill = (_UNKNOWN, None)
                ins = _insets(tcpr, names=("marL", "marT", "marR", "marB"))
                out.append(_Frame(item, f"table '{item.name}' cell ({ri + 1},{ci + 1})", paras,
                                  (x, y, span_w, span_h), (ins[0] * sx, ins[1] * sy, ins[2] * sx, ins[3] * sy),
                                  True, fill, min_pt))
                x += w
            y += heights[ri] * sy
        return out
    txbody = item.el.find(_q("p:txBody"))
    if txbody is None:
        return out
    bodypr = txbody.find(_q("a:bodyPr"))
    scale, cut = 1.0, 0.0
    norm = bodypr.find(_q("a:normAutofit")) if bodypr is not None else None
    if norm is not None:
        scale = int(norm.get("fontScale", 100000)) / 100000
        cut = int(norm.get("lnSpcReduction", 0)) / 100000
    chain = styles.chain(item, slide)
    font_ref = item.el.find("p:style/a:fontRef", NS)
    color_chain = [chain[0], font_ref] + chain[1:]
    paras = _paragraphs(txbody, chain, theme, color_chain, scale, cut)
    wrap = True
    if bodypr is not None and (bodypr.get("wrap") == "none" or bodypr.get("vert", "horz") not in ("horz", "")):
        wrap = False
    ins = _insets(bodypr)
    out.append(_Frame(item, f"{item.label()}", paras, item.box,
                      (ins[0] * sx, ins[1] * sy, ins[2] * sx, ins[3] * sy), wrap, _fill(item, theme), min_pt))
    return out


def _contains(outer, inner, tol: float = TOL_EMU) -> bool:
    return (outer[0] - tol <= inner[0] and outer[1] - tol <= inner[1]
            and inner[0] + inner[2] <= outer[0] + outer[2] + tol and inner[1] + inner[3] <= outer[1] + outer[3] + tol)


def _intersection(a, b) -> float:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _has_text(item: _Item) -> bool:
    return bool(item.el.findtext(".//a:t", default="", namespaces=NS).strip()) if item.kind != "group" else False


# ======================================================================================================
# Geometry checks
# ======================================================================================================

def default_allow_overlap(slide_index: int, name_a: str, name_b: str) -> bool:
    """Overlaps meant by design: a background/band/card ("bg:") under anything, a caption on its picture."""
    return any(n.startswith("bg:") or n.startswith(("caption:", "cap:")) for n in (name_a, name_b))


def check_geometry(data: bytes, *, min_body_pt: float = 12, min_note_pt: float = 10, min_diagram_pt: float = 10,
                   contrast_min: float = 4.5,
                   allow_overlap: Callable[[int, str, str], bool] | None = None) -> list[str]:
    """What a reader would see wrong on each slide; an empty list when nothing is.

    `allow_overlap(slide_index, name_a, name_b) -> bool` (slide_index 1-based) decides which overlapping
    top-level shapes are intended; it replaces `default_allow_overlap` (call that inside to extend it).
    """
    from . import slide_measure

    try:
        prs = _open(data)
    except Exception as exc:
        return [f"deck: python-pptx cannot open it ({type(exc).__name__}: {exc})"]
    allow = allow_overlap or default_allow_overlap
    styles = _Styles(prs)
    sw, sh = prs.slide_width, prs.slide_height
    min_area = 0.02 * EMU_IN * EMU_IN
    problems: list[str] = []
    for n, slide in enumerate(prs.slides, 1):
        at = f"slide {n}"
        theme = styles.theme(slide.slide_layout.slide_master)
        background = _slide_background(slide, theme)
        items = _items(slide)

        # Inside the slide.
        for it in items:
            if it.box is None:
                continue
            x, y, w, h = it.box
            for side, over in (("left", -x), ("top", -y), ("right", x + w - sw), ("bottom", y + h - sh)):
                if over > TOL_EMU:
                    problems.append(f"{at}: shape {it.label()} extends past the {side} edge by {_inch(over)} in")

        # Text: size, fit, contrast.
        for it in items:
            if it.kind in ("group", "connector", "picture", "chart", "graphicframe"):
                continue
            for fr in _frames(it, slide, styles, theme, (min_body_pt, min_note_pt, min_diagram_pt)):
                runs = [r for p in fr.paras for r in p.runs if r.text.strip()]
                if not runs:
                    continue
                small = min(runs, key=lambda r: r.size)
                if small.size < fr.min_pt - 1e-6:
                    problems.append(f"{at}: {small.size:g} pt text '{_excerpt(small.text)}' in {fr.where} "
                                    f"is below {fr.min_pt:g} pt")
                if fr.wrap and fr.box is not None:
                    l, t, r, b = fr.insets
                    width_pt = (fr.box[2] - l - r) / EMU_PT
                    room = (fr.box[3] - t - b) / EMU_PT
                    need = _text_height_pt(fr.paras, width_pt)
                    if need > room * 1.04 + 0.5:
                        problems.append(f"{at}: text in {fr.where} needs about {need / 72:.2f} in but the box "
                                        f"holds {max(room, 0) / 72:.2f} in (overflow)")
                behind = _behind(fr, it, items, theme, background)
                if behind:
                    worst = None
                    for run in runs:
                        if run.color:
                            ratio = slide_measure.contrast(run.color, behind)
                            if worst is None or ratio < worst[0]:
                                worst = (ratio, run)
                    if worst and worst[0] < contrast_min - 1e-9:
                        ratio, run = worst
                        problems.append(f"{at}: text '{_excerpt(run.text)}' in {fr.where} has contrast "
                                        f"{ratio:.2f}:1 ({run.color} on {behind}), below {contrast_min:g}:1")

        # Overlaps of top-level shapes.
        tops = [it for it in items if it.depth == 0 and it.box and it.kind != "connector"
                and it.box[2] * it.box[3] > 0 and not (it.kind == "placeholder" and not _has_text(it))]
        for i, a in enumerate(tops):
            for b in tops[i + 1:]:
                area = _intersection(a.box, b.box)
                if area <= min_area:
                    continue
                if (a.kind == "group" and _contains(a.box, b.box)) or (b.kind == "group" and _contains(b.box, a.box)):
                    continue
                if allow(n, a.name, b.name):
                    continue
                problems.append(f"{at}: shapes '{a.name}' and '{b.name}' overlap by "
                                f"{area / EMU_IN / EMU_IN:.2f} in²")

        # Diagrams: glue, grouping.
        for it in items:
            if it.kind == "connector" and it.in_dg and "free" not in it.name.lower():
                cnv = it.el.find("p:nvCxnSpPr/p:cNvCxnSpPr", NS)
                missing = [end for end, tag in (("start", "a:stCxn"), ("end", "a:endCxn"))
                           if cnv is None or cnv.find(_q(tag)) is None]
                if missing:
                    problems.append(f"{at}: connector {it.label()} is not glued at its {' and '.join(missing)}")
            if it.name.startswith("dg:") and it.kind != "group" and not it.in_dg:
                problems.append(f"{at}: diagram shape '{it.name}' is not inside a dg: group")

        # Alt text.
        for it in items:
            if it.kind == "picture" or it.kind == "chart" or (it.kind == "group" and it.name.startswith("dg:")):
                cnv = it.el.find("./*/p:cNvPr", NS)
                descr = (cnv.get("descr") or "").strip() if cnv is not None else ""
                what = {"picture": "picture", "chart": "chart"}.get(it.kind, "diagram")
                if not descr:
                    problems.append(f"{at}: {what} {it.label()} has no alt text (descr)")
                elif _FILE_NAME.fullmatch(descr):
                    # python-pptx's add_picture writes the file name there; a reader learns nothing from it.
                    problems.append(f"{at}: {what} {it.label()} has no alt text (descr is only the file name "
                                    f"{descr!r})")

        # Reading order: the title first.
        tops_all = [it for it in items if it.depth == 0]
        for pos, it in enumerate(tops_all):
            ph = _ph(it.el)
            if ph and ph[0] in _TITLE_TYPES:
                if pos:
                    problems.append(f"{at}: title '{it.name}' is shape {pos + 1} in reading order, not the first")
                break

        # Z-order: text hidden under a later opaque shape.
        leaves = [it for it in items if it.kind != "group" and it.box]
        for i, a in enumerate(leaves):
            if not _has_text(a):
                continue
            for b in leaves[i + 1:]:
                if b.kind in ("connector", "chart", "table", "graphicframe"):
                    continue
                if _fill(b, theme)[0] == _NONE and b.kind != "picture":
                    continue
                if _contains(b.box, a.box, 0) and b.box[2] * b.box[3] > 0:
                    problems.append(f"{at}: text in {a.label()} is hidden under '{b.name}'")
                    break
    return problems


def _behind(fr: _Frame, it: _Item, items: list[_Item], theme: _Theme, background: str | None) -> str | None:
    """The colour behind a text frame: its own fill, else the topmost earlier shape whose box holds the frame's
    centre, else the slide background. None when that is a picture, gradient or otherwise unknown."""
    kind, hexed = fr.fill
    if kind == _SOLID:
        return hexed
    if kind == _UNKNOWN or fr.box is None:
        return None
    cx, cy = fr.box[0] + fr.box[2] / 2, fr.box[1] + fr.box[3] / 2
    for other in reversed(items[: it.order]):
        if other.box is None or other.kind in ("group", "connector"):
            continue
        x, y, w, h = other.box
        if not (x <= cx <= x + w and y <= cy <= y + h):
            continue
        okind, ohex = _fill(other, theme)
        if okind == _SOLID:
            return ohex
        if okind == _UNKNOWN:
            return None
    return background


# ======================================================================================================
# Inspection
# ======================================================================================================

def _bounds(box) -> dict | None:
    if box is None:
        return None
    return {k: round(v / EMU_IN, 3) for k, v in zip(("left", "top", "width", "height"), box)}


def inspect(data: bytes) -> list[dict]:
    """One dict per slide: {"index", "layout", "shapes": [...]}; each shape: name, kind, bounds (inches, on the
    slide), text excerpt, resolved font sizes, descr, plus chart_type / rows / cols / children where they apply."""
    prs = _open(data)
    styles = _Styles(prs)
    out = []
    for n, slide in enumerate(prs.slides, 1):
        theme = styles.theme(slide.slide_layout.slide_master)
        items = _items(slide)
        records: dict[int, dict] = {}
        top: list[dict] = []
        for it in items:
            cnv = it.el.find("./*/p:cNvPr", NS)
            rec = {"name": it.name, "kind": it.kind, "bounds": _bounds(it.box),
                   "descr": (cnv.get("descr") or "") if cnv is not None else ""}
            if it.kind == "placeholder":
                rec["placeholder"] = (_ph(it.el) or ("", ""))[0]
            if it.kind == "chart":
                try:
                    rec["chart_type"] = it.shape.chart.chart_type.name
                except Exception:
                    rec["chart_type"] = None
            if it.kind == "table":
                rec["rows"], rec["cols"] = len(it.shape.table.rows), len(it.shape.table.columns)
            if it.kind not in ("group", "connector", "picture", "chart", "graphicframe"):
                frames = _frames(it, slide, styles, theme, (0, 0, 0))
                text = "\n".join(" | ".join(p.text for p in fr.paras) for fr in frames)
                rec["text"] = _excerpt(text, 80)
                rec["font_sizes"] = sorted({round(r.size, 1) for fr in frames for p in fr.paras for r in p.runs
                                            if r.text.strip()})
            if it.kind == "group":
                rec["children"] = []
            records[it.order] = rec
            (records[it.groups[-1].order]["children"] if it.groups else top).append(rec)
        out.append({"index": n, "layout": slide.slide_layout.name, "shapes": top})
    return out


def font_runs(data: bytes) -> list[tuple[int, str, str, float]]:
    """(slide, shape name, run text, resolved size in pt) for every non-empty run, tables included."""
    prs = _open(data)
    styles = _Styles(prs)
    out = []
    for n, slide in enumerate(prs.slides, 1):
        theme = styles.theme(slide.slide_layout.slide_master)
        for it in _items(slide):
            if it.kind in ("group", "connector", "picture", "chart", "graphicframe"):
                continue
            for fr in _frames(it, slide, styles, theme, (0, 0, 0)):
                out += [(n, it.name, r.text, r.size) for p in fr.paras for r in p.runs if r.text.strip()]
    return out
