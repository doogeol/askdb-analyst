"""The layout model of a deck: every slide as positioned elements, in inches, before any file is written.

slides.py turns an answer into a deck model (what goes on which slide); this module places it on the 16:9 page of
the design system (askdb/slide_theme.py). The .pptx writer (askdb/pptx_deck.py), the PIL preview
(askdb/slide_preview.py) and the geometry checks all read the same plan, so the preview and the checks see what
the file holds.

Plan      = {"size": [13.333, 7.5], "theme": "light"|"dark", "palette": {role: "RRGGBB"},
             "title": str, "date": str, "slides": [SlidePlan]}
SlidePlan = {"layout": str (slide_theme.LAYOUTS key), "title": str, "number": int, "elements": [El],
             "notes": str, "footer": {"left": str, "number": str} | None}

Every element: {"kind", "x", "y", "w", "h", "name": str, "alt"?: str, "role"?: str}
  x, y, w, h   inches from the page's top-left; the box an element may paint in (text included)
  role         "title" | "body" | "caption" | "footer" | "number" | "note" | ... (what the checks judge it by)
  placeholder  optional: the layout placeholder it fills: [kind, idx] (slide_theme.LAYOUTS)
  layout       True: drawn by the slide layout itself (the accent rule); the writer skips it, the preview draws it

kind "text"      {"paras": [Para], "fill": hex|None, "line": hex|None, "anchor": "top"|"middle"|"bottom",
                  "inset": inches, "wrap": True}
kind "shape"     {"shape": SHAPE, "fill": hex|None, "line": hex|None, "line_w": pt, "dash": None|"dash"|"dot",
                  "radius": inches (roundRect), "paras": [Para] (may be empty), "anchor", "inset",
                  "id": str (what connectors glue to; unique on its slide)}
                  SHAPE: "rect" "roundRect" "ellipse" "diamond" "can" "foldedCorner" "parallelogram" "pill"
                  "predefined" (a process box with double sides)
kind "line"      {"x1", "y1", "x2", "y2", "color": hex, "width": pt, "dash": None|"dash"|"dot",
                  "head": bool (arrow at the start), "tail": bool (arrow at the end)}
kind "connector" a line glued to shapes: {"points": [[x, y], ...] (the drawn route, 2+ points, orthogonal),
                  "begin": [shape id, site] | None, "end": [shape id, site] | None, "color", "width", "dash",
                  "head", "tail"}; site: "top" | "left" | "bottom" | "right"
kind "table"     {"cols": [inches], "rows": [inches], "cells": [[Cell]], "header_rows": int, "line": hex}
                  Cell = {"paras": [Para], "fill": hex, "anchor": "top"|"middle", "inset": inches}
kind "chart"     {"chart": Chart}   Chart = {"type": "bar"|"hbar"|"stacked"|"line"|"area"|"pie"|"donut"|"scatter",
                  "title": str, "categories": [str], "series": [{"name", "values": [num|None], "color": hex,
                  "xv"?: [num]}], "number_format": str, "labels": bool, "legend": bool, "x_title": str,
                  "y_title": str, "ink": hex, "muted": hex, "grid": hex, "point_colors"?: [hex]}
kind "picture"   {"data": bytes, "ext": "png"|"jpg", "px": [width, height]}
kind "group"     {"children": [El]}   children's coordinates are page inches too

Para = {"runs": [Run], "align": "left"|"center"|"right", "level": 0..2, "bullet": None|"•"|"–",
        "space_after": pt, "line_spacing": float (a multiple of the size; 1.2 is PowerPoint's single spacing)}
Run  = {"text": str, "size": pt, "color": hex, "bold": bool, "italic": bool, "mono": bool, "field"?: "slidenum"}

Colours are "RRGGBB" without '#'. Painting order is list order (later on top); a group paints as one.
"""
from __future__ import annotations

import io
import math
import re

from . import chart as chart_spec_layer, diagram_svg, keywords, md, slide_measure as sm, slide_theme as T, slides

PT = 72.0
INSET_TEXT = 0.0          # title and body frames sit on the grid; boxes with a fill take their own inset
CELL_INSET = 0.07
DIAGRAM_TEXT_MIN = T.SIZE["diagram_min"]

MARK_COLOURS = {"light": dict(keywords.COLOURS), "dark": dict(keywords.COLOURS_DARK)}   # the app's mark colours


# ---- text ------------------------------------------------------------------------------------------------------

def runs(text: str, size: float, color: str, ctx: dict, bold: bool = False, markdown: bool = True,
         italic: bool = False) -> list[dict]:
    """Runs of a text with inline Markdown and keyword marks: a mark is a coloured bold run when the 키워드 색
    option is on (its words alone otherwise); `code` spans are monospace."""
    out = []
    clean = slides._clean(text)
    if markdown:   # md.inline reads the marks as the page does: a run with "kw", inside bold or italic too
        pieces = md.inline(clean)
    else:
        pieces = [{"text": part["text"], "kw": part.get("kind"), "bold": False, "italic": False, "code": False,
                   "strike": False} for part in slides.mark_parts(clean)]
    for piece in pieces:
        if not piece["text"]:
            continue
        kind = piece.get("kw") if ctx["opts"]["marks"] else None
        colour = MARK_COLOURS[ctx["mode"]].get(kind, color) if kind else color
        out.append({"text": piece["text"], "size": size, "color": colour, "bold": bold or piece["bold"] or bool(kind),
                    "italic": italic or piece["italic"], "mono": piece["code"]})
    return out or [{"text": "", "size": size, "color": color, "bold": bold, "italic": False, "mono": False}]


def para(run_list: list[dict], align: str = "left", level: int = 0, bullet: str | None = None,
         space_after: float = 0, line_spacing: float = sm.LINE) -> dict:
    return {"runs": run_list, "align": align, "level": level, "bullet": bullet, "space_after": space_after,
            "line_spacing": line_spacing}


def plain_of(paras: list[dict]) -> str:
    return "\n".join("".join(r["text"] for r in p["runs"]) for p in paras)


def paras_height(paras: list[dict], width: float) -> float:
    """Inches the paragraphs take in a frame `width` inches wide (bullets hang 0.25 in, 0.35 in a level)."""
    total = 0.0
    for p in paras:
        first = p["runs"][0] if p["runs"] else {"size": 12, "bold": False, "mono": False}
        size = first["size"]
        indent = 0.35 * p.get("level", 0) + (0.25 if p.get("bullet") else 0)
        text = "".join(r["text"] for r in p["runs"])
        n = len(sm.wrap(text, (width - indent) * PT, size, first.get("bold", False), first.get("mono", False)))
        total += (n * size * p.get("line_spacing", sm.LINE) + p.get("space_after", 0)) / PT
    return total


def text_el(x, y, w, h, paras, name, role="body", anchor="top", inset=INSET_TEXT, fill=None, line=None,
            placeholder=None) -> dict:
    el = {"kind": "text", "x": x, "y": y, "w": w, "h": h, "paras": paras, "name": name, "role": role,
          "anchor": anchor, "inset": inset, "fill": fill, "line": line, "wrap": True}
    if placeholder:
        el["placeholder"] = list(placeholder)
    return el


def shape_el(shape, x, y, w, h, name, fill=None, line=None, line_w=0.75, dash=None, radius=None, paras=None,
             anchor="middle", inset=0.08, ident=None, role="shape") -> dict:
    el = {"kind": "shape", "shape": shape, "x": x, "y": y, "w": w, "h": h, "name": name, "fill": fill, "line": line,
          "line_w": line_w, "dash": dash, "radius": radius, "paras": paras or [], "anchor": anchor, "inset": inset,
          "role": role}
    if ident:
        el["id"] = ident
    return el


def fit_paras(make, width: float, height: float, sizes) -> tuple[list[dict], float]:
    """(paragraphs, size): `make(size)` at the largest size whose paragraphs fit `width` x `height`."""
    sizes = list(sizes)
    for size in sizes:
        made = make(size)
        if paras_height(made, width) <= height + 1e-6:
            return made, size
    return make(sizes[-1]), sizes[-1]


def _title_paras(text: str, ctx: dict, box_w: float, sizes=(T.SIZE["title"], T.SIZE["title_min"]), lines: int = 2,
                 color=None) -> list[dict]:
    """A title on at most `lines` lines: the largest size that does it, cut with … at the smallest."""
    color = color or ctx["p"]["ink"]
    clean = md.plain(slides.strip_marks(text)) if "**" not in text else slides.strip_marks(text)
    for size in sizes:
        if len(sm.wrap(md.plain(clean), box_w * PT, size, True)) <= lines:
            return [para(runs(clean, size, color, ctx, bold=True))]
    size = sizes[-1]
    wrapped = sm.wrap(md.plain(clean), box_w * PT, size, True)[:lines]
    wrapped[-1] = sm.cut_to(wrapped[-1] + " …", box_w * PT - size, size, True)
    return [para(runs(" ".join(wrapped), size, color, ctx, bold=True, markdown=False))]


# ---- the plan --------------------------------------------------------------------------------------------------

LAYOUT_OF = {"title": "title", "summary": "content", "section": "section", "content": "content",
             "two_column": "two_column", "table": "table", "chart": "chart", "diagram": "diagram", "kpi": "kpi",
             "quote": "quote", "image": "image", "appendix": "appendix"}


def plan(deck: dict, project_id: str, opts: dict, pictures=None, shots: dict | None = None) -> dict:
    """The deck laid out: one SlidePlan a slide of the deck model, numbered, with footers. `shots`: page -> PNG
    of a web app's first screen (slides.to_pptx)."""
    template = opts.get("template") if opts.get("template") in T.TEMPLATES else "light"
    p = T.palette(template)
    ctx = {"p": p, "mode": p["mode"], "opts": opts, "pictures": pictures, "shots": shots or {}, "template": template,
           "colours": T.diagram_colours(template), "project": project_id}
    models = deck["slides"][:slides.MAX_SLIDES]
    date = str(deck.get("date") or "")
    foot = " · ".join(x for x in ("askdb", slides._cut(str(project_id or deck.get("project") or ""), 40),
                                  f"답변 {date}" if date else "") if x)
    if any(m.get("kind") == "appendix" for m in models):
        foot += " · 출처는 부록"
    out = []
    total = len(models)
    for number, model in enumerate(models, 1):
        if model.get("headline"):
            model = {**model, "title": model["headline"]}
        layout = LAYOUT_OF.get(model.get("kind"), "content")
        statement = (model.get("focus") and model.get("kind") == "content" and len(model["blocks"]) == 1
                     and model["blocks"][0]["type"] == "para" and len(model["blocks"][0]["text"]) <= 84)
        if statement:
            layout = "section"
        slide = {"layout": layout, "title": slides.strip_marks(md.plain(model.get("title") or "")), "number": number,
                 "elements": [], "notes": model.get("notes", "") if opts.get("notes", True) else "",
                 "footer": None if layout == "title" else {"left": foot, "number": f"{number} / {total}"}}
        builder = _statement if statement else BUILDERS.get(model.get("kind"), _content)
        try:
            builder(slide, model, ctx)
        except Exception as exc:   # a slide that cannot be laid out says so; the deck still opens
            slide["elements"] = []
            _title(slide, model, ctx)
            slide["elements"].append(_message_box(T.MARGIN + 2, 2.6, T.CONTENT_W - 4, 1.4,
                                                  f"이 슬라이드를 그리지 못했습니다: {slides._cut(str(exc), 120)}", ctx))
        if slide["footer"]:
            _footer(slide, ctx)
        out.append(slide)
    return {"size": [T.PAGE_W, T.PAGE_H], "theme": template, "palette": p, "title": deck.get("title", ""),
            "date": date, "slides": out}


def _footer(slide: dict, ctx: dict):
    p = ctx["p"]
    x, y, w, h = T.FOOTER["ftr"]
    slide["elements"].append(text_el(x, y, w, h, [para(runs(slide["footer"]["left"], T.SIZE["foot"], p["soft"], ctx,
                                                           markdown=False))],
                                     "foot:source", role="footer", anchor="middle", placeholder=("ftr", 11)))
    x, y, w, h = T.FOOTER["sldNum"]
    number, total = slide["footer"]["number"].split(" / ")
    slide["elements"].append(text_el(x, y, w, h, [para([
        {"text": number, "size": T.SIZE["foot"], "color": p["soft"], "bold": False, "italic": False, "mono": False,
         "field": "slidenum"},
        {"text": f" / {total}", "size": T.SIZE["foot"], "color": p["soft"], "bold": False, "italic": False, "mono": False}],
        align="right")], "foot:number", role="number", anchor="middle", placeholder=("sldNum", 12)))


def _title(slide: dict, model: dict, ctx: dict, rule: bool = True):
    x, y, w, h = T.placeholder(slide["layout"], "title")
    slide["elements"].append(text_el(x, y, w, h, _title_paras(model.get("title") or "", ctx, w), "title",
                                     role="title", anchor="bottom", placeholder=("title", 0)))
    if rule:
        slide["elements"].append({**shape_el("rect", T.MARGIN, T.RULE_Y, T.RULE_W, T.RULE_H, "bg:rule",
                                             fill=ctx["p"]["accent"]), "layout": True})


def _lead(slide: dict, model: dict, ctx: dict, top: float = T.BODY_Y) -> float:
    """A sentence or two that introduces the slide's drawing, under the title (16 pt, two lines at most);
    returns the inches it takes."""
    text = model.get("lead")
    if not text:
        return 0.0
    p = ctx["p"]
    made, _ = fit_paras(lambda s: [para(runs(text, s, p["muted"], ctx))], T.CONTENT_W, 0.6, (T.SIZE["sub"], 14))
    h = min(paras_height(made, T.CONTENT_W), 0.6)
    slide["elements"].append(text_el(T.MARGIN, top - 0.05, T.CONTENT_W, h + 0.02, made, "lead", role="body"))
    return h + 0.12


def _message_box(x, y, w, h, text: str, ctx: dict) -> dict:
    """A visible box in place of what could not be put in (never silent)."""
    p = ctx["p"]
    return shape_el("roundRect", x, y, w, h, "note:missing", fill=p["paper2"], line=p["rule2"], dash="dash",
                    radius=0.08, paras=[para(runs(text, T.SIZE["small"], p["muted"], ctx, markdown=False), "center")],
                    inset=0.15, role="note")


# ---- cover, section, quote -------------------------------------------------------------------------------------

def _cover(slide: dict, model: dict, ctx: dict):
    p = ctx["p"]
    x, y, w, h = T.placeholder("title", "ctrTitle")
    paras = _title_paras(model.get("title") or "", ctx, w, (T.SIZE["cover"], 32, T.SIZE["cover_min"]), 3)
    slide["elements"].append({**shape_el("rect", T.MARGIN, y - 0.22, T.RULE_W * 1.4, 0.06, "bg:rule", fill=p["accent"]),
                              "layout": True})
    slide["elements"].append(text_el(x, y, w, h, paras, "title", role="title", anchor="bottom",
                                     placeholder=("ctrTitle", 0)))
    if model.get("subtitle"):
        x, y, w, h = T.placeholder("title", "subTitle")
        slide["elements"].append(text_el(x, y, w, h, [para(runs(model["subtitle"], T.SIZE["body"], p["muted"], ctx))],
                                         "subtitle", role="body", placeholder=("subTitle", 1)))


def _section(slide: dict, model: dict, ctx: dict):
    p = ctx["p"]
    x, y, w, h = T.placeholder("section", "title")
    slide["elements"].append({**shape_el("rect", T.MARGIN, y - 0.2, T.RULE_W, T.RULE_H, "bg:rule", fill=p["accent"]),
                              "layout": True})
    slide["elements"].append(text_el(x, y, w, h, _title_paras(model.get("title") or "", ctx, w,
                                                              (T.SIZE["section"], 30, 28), 2),
                                     "title", role="title", anchor="bottom", placeholder=("title", 0)))
    if model.get("subtitle"):
        x, y, w, h = T.placeholder("section", "body", 1)
        slide["elements"].append(text_el(x, y, w, h, [para(runs(model["subtitle"], T.SIZE["body"], p["muted"], ctx))],
                                         "subtitle", placeholder=("body", 1)))


def _statement(slide: dict, model: dict, ctx: dict):
    """A short claim and its qualification share the middle of the page, with a native title and body."""
    p = ctx["p"]
    x, y, w, h = T.placeholder("section", "title")
    if model.get("comparison"):
        before, after = model["comparison"]

        def change(size):
            return [para(runs(before, size, p["muted"], ctx, bold=True)
                         + runs(" → ", size, p["muted"], ctx)
                         + runs(after, size, p["link"], ctx, bold=True))]

        title, _ = fit_paras(change, w - .2, h, (54, 49, 44, 39, 34))
    else:
        title = _title_paras(model["title"], ctx, w - .2, (32, 30, 28))
    slide["elements"].append(text_el(x, y, w, h, title, "title", role="title", anchor="middle",
                                     placeholder=("title", 0)))
    slide["elements"].append({**shape_el("rect", x, y - .2, T.RULE_W, T.RULE_H, "bg:rule",
                                          fill=p["accent"]), "layout": True})
    if model.get("topic") and len(model["topic"]) <= 32:
        topic = [para(runs(model["topic"], 16, p["link"], ctx, bold=True))]
        slide["elements"].append(text_el(x, y - .8, w, .45, topic, "topic", anchor="middle"))
    if model.get("action"):
        for (label, value), left, width in zip(model["action"].items(), (0, 2.65, 6.3), (2.4, 3.4, w - 6.3)):
            tag = [para(runs(label, 14, p["link"], ctx, bold=True))]
            values, _ = fit_paras(lambda s: [para(runs(value, s, p["ink"], ctx, bold=True))],
                                  width - .08, 1.55, (21, 19, 18, 16))
            slide["elements"].append(text_el(x + left, y + h + .25, width, .4, tag, f"label:{label}"))
            slide["elements"].append(text_el(x + left, y + h + .7, width, 1.65, values, f"action:{label}"))
        return
    body = model["blocks"][0]["text"]
    paragraphs, _ = fit_paras(lambda size: [para(runs(body, size, p["muted"], ctx))], w - .2, 1.9, (23, 21, 19, 18))
    slide["elements"].append(text_el(x, y + h + .08, w, 2.15, paragraphs, "body", placeholder=("body", 1)))


def _quote(slide: dict, model: dict, ctx: dict):
    p = ctx["p"]
    block = model["blocks"][0]
    x, y, w, h = T.placeholder("quote", "body", 1)
    made, _ = fit_paras(lambda s: [para(runs(block["text"], s, p["ink"], ctx), line_spacing=1.35)], w - 0.4, h,
                        (T.SIZE["quote"], 24, 20, 18))
    slide["elements"].append(shape_el("rect", x - 0.3, y + 0.1, 0.08, min(h - 0.2, paras_height(made, w - 0.4) + 0.1),
                                      "bg:quote-bar", fill=p["accent"]))
    slide["elements"].append(text_el(x, y, w, h, made, "quote", anchor="middle", placeholder=("body", 1)))
    x, y, w, h = T.placeholder("quote", "body", 2)
    slide["elements"].append(text_el(x, y, w, h, [para(runs(model.get("title") or "", T.SIZE["small"], p["muted"], ctx,
                                                            markdown=False))],
                                     "quote-source", role="caption", placeholder=("body", 2)))


# ---- content: text, callouts, code, app cards ------------------------------------------------------------------

def _text_paras(block: dict, size: float, ctx: dict) -> list[dict]:
    p = ctx["p"]
    kind = block["type"]
    if kind == "bullets":
        out = []
        for item in block["items"]:
            level = min(item.get("level", 0), 2)
            s = size if level == 0 else max(size - 2, 14)
            text = item["text"]
            numbered = re.match(r"(\d{1,3})\. ", text)
            out.append(para(runs(text, s, p["ink"] if level == 0 else p["muted"], ctx), level=level,
                            bullet=None if numbered else ("•" if level == 0 else "–"),
                            space_after=8 if level == 0 else 4))
        return out
    if kind == "para":
        return [para(runs(block["text"], size, p["ink"], ctx), space_after=10)]
    if kind == "note":
        return [para(runs(block["text"], T.SIZE["small"], p["muted"], ctx), space_after=6)]
    return []


def _callout_el(x, y, w, block: dict, ctx: dict, size: float) -> tuple[list[dict], float]:
    p = ctx["p"]
    bar = {"warn": p["warn_bar"], "tip": p["tip_bar"]}.get(block.get("kind"), p["note_bar"])
    word = {"warn": "주의", "tip": "팁", "note": "참고"}.get(block.get("kind"), "참고")
    inner = w - 0.45
    paras = [para(runs(block.get("title") or word, size, p["ink"], ctx, bold=True), space_after=4)]
    if block.get("text"):
        paras.append(para(runs(block["text"], size, p["ink"], ctx)))
    h = paras_height(paras, inner) + 0.3
    card = shape_el("rect", x, y, w, h, "callout", fill=p["card"], paras=paras, anchor="top", inset=0.15,
                    role="body")
    card["inset_l"] = 0.3
    return [card, shape_el("rect", x, y, 0.07, h, "bg:callout-bar", fill=bar)], h


def _code_el(x, y, w, block: dict, ctx: dict, room: float) -> tuple[list[dict], float]:
    p = ctx["p"]
    lines = block["text"].split("\n")
    most = max(1, int((room - 0.3 - (0.25 if block.get("more") else 0)) * PT / (T.SIZE["code_min"] * 1.15)))
    if len(lines) > most:   # what does not fit goes on with the rest (the appendix and the notes)
        block = {**block, "more": block.get("more", 0) + len(lines) - most + 1}
        lines = lines[:most - 1]
    size = T.SIZE["code"]
    for size in (T.SIZE["code"], 13, T.SIZE["code_min"]):
        if slide_lines_h(len(lines), size) + 0.3 <= room and all(
                sm.width(l, size, mono=True) <= (w - 0.3) * PT for l in lines):
            break
    paras = [para([{"text": line or " ", "size": size, "color": p["ink"], "bold": False, "italic": False, "mono": True}],
                  line_spacing=1.15 * 1.0) for line in lines]
    for pr in paras:
        pr["line_spacing"] = 1.15
    if block.get("more"):
        paras.append(para([{"text": f"… 이하 {block['more']}줄은 부록과 노트에", "size": T.SIZE["code_min"],
                            "color": p["muted"], "bold": False, "italic": True, "mono": False}]))
    while len(paras) > 2 and paras_height(paras, w - 0.3) + 0.3 > room:   # never past the body: lines go on
        dropped = paras.pop(-2 if block.get("more") else -1)
        more = (block.get("more") or 0) + 1
        block = {**block, "more": more}
        if paras[-1]["runs"][0]["text"].startswith("… 이하"):
            paras[-1]["runs"][0]["text"] = f"… 이하 {more}줄은 부록과 노트에"
        else:
            paras.append(para([{"text": f"… 이하 {more}줄은 부록과 노트에", "size": T.SIZE["code_min"],
                                "color": p["muted"], "bold": False, "italic": True, "mono": False}]))
        del dropped
    h = paras_height(paras, w - 0.3) + 0.3
    return [shape_el("rect", x, y, w, h, "code", fill=p["code_fill"], line=p["rule"], paras=paras, anchor="top",
                     inset=0.15, role="body")], h


def slide_lines_h(n: int, size: float) -> float:
    return n * size * 1.15 / PT


def _app_el(x, y, w, block: dict, ctx: dict) -> list[dict]:
    p = ctx["p"]
    h = 2.6
    paras = [para(runs("AI가 만든 앱", T.SIZE["small"], p["accent"], ctx, bold=True, markdown=False), space_after=6),
             para(runs(block.get("title") or "앱", 24, p["ink"], ctx, bold=True, markdown=False), space_after=8)]
    if block.get("text"):
        paras.append(para(runs(slides._cut(block["text"], 200), T.SIZE["sub"], p["muted"], ctx, markdown=False),
                          space_after=10))
    paras.append(para(runs("움직이는 앱은 askdb에서 답변을 열어 실행하세요. 슬라이드에는 소개만 넣었습니다.",
                           T.SIZE["small"], p["soft"], ctx, markdown=False)))
    h = max(h, paras_height(paras, w * .62 - 0.5) + 0.5)
    out = [shape_el("roundRect", x, y, w * .62, h, "app-card", fill=p["card"], line=p["rule"], radius=0.12,
                    paras=paras, anchor="top", inset=0.25, role="body")]
    shot = ctx.get("shots", {}).get(block.get("page")) if isinstance(block.get("page"), str) else None
    thumb = shot if isinstance(shot, (bytes, bytearray)) else None   # appshot's picture, made by the caller
    tx, tw = x + w * .62 + 0.3, w * .38 - 0.3
    got = slides._picture_bytes(thumb) if thumb else None
    if got:
        data, ext, pw, ph = got
        scale = min(tw / pw, h / ph)
        out.append({"kind": "picture", "x": tx, "y": y, "w": pw * scale, "h": ph * scale, "data": data, "ext": ext,
                    "px": [pw, ph], "name": "app-thumb", "alt": f"앱 첫 화면: {block.get('title', '')}"})
    else:
        out.append(shape_el("roundRect", tx, y, tw, h, "bg:app-placeholder", fill=p["paper2"], line=p["rule"],
                            dash="dash", radius=0.12,
                            paras=[para(runs("앱 화면 미리보기 없음", T.SIZE["small"], p["muted"], ctx, markdown=False),
                                        "center")], inset=0.2, role="note"))
    return out


def _content(slide: dict, model: dict, ctx: dict):
    """Title and body: text in the body placeholder, then callouts, code panels and cards below it, at the
    largest body size (18 → 16 pt) that fits; two columns for a long list of short items."""
    _title(slide, model, ctx)
    blocks = model.get("blocks") or []
    layout = slide["layout"]
    if layout == "two_column":
        return _two_columns(slide, blocks, ctx)
    summary = model.get("kind") == "summary"
    sizes = (20, 18) if summary else (T.SIZE["body"], 17, T.SIZE["body_min"])
    x, y0, w, room = T.MARGIN, T.BODY_Y, T.CONTENT_W, T.BODY_H
    if model.get("focus") and len(blocks) == 1 and blocks[0]["type"] in ("bullets", "para"):
        # Spacing is part of the measurement, never inserted after the text has been fitted.
        for size in (24, 22, 20, 18, 17):
            body = _text_paras(blocks[0], size, ctx)
            for point in body[:-1]:
                point["space_after"] = size * .86
            if paras_height(body, w - .28) < room - .48:
                slide["elements"].append(text_el(x, y0 + .08, w, room - .38, body, "body",
                                                 anchor="middle", placeholder=("body", 1)))
                return
    if layout == "appendix":
        sizes = (T.SIZE["small"] + 2, T.SIZE["small"])
    for size in sizes:
        els, used = _stack(blocks, x, y0, w, room, size, ctx, summary)
        if used <= room + 1e-6:
            break
    slide["elements"] += els


def _stack(blocks, x, y0, w, room, size, ctx, summary=False) -> tuple[list[dict], float]:
    els, y, first_text = [], y0, True
    run: list[dict] = []

    def flush_text():
        nonlocal y, first_text
        if not run:
            return
        paras = [pp for b in run for pp in _text_paras(b, size, ctx)]
        if summary:
            for pp in paras:
                pp["space_after"] = 14
        h = paras_height(paras, w)
        els.append(text_el(x, y, w, max(h, 0.3), paras, "body" if first_text else "text",
                           placeholder=("body", 1) if first_text else None))
        first_text = False
        y += h + 0.12
        run.clear()

    for block in blocks:
        kind = block["type"]
        if kind in ("bullets", "para", "note"):
            run.append(block)
            continue
        flush_text()
        if kind == "callout":
            made, h = _callout_el(x, y, w, block, ctx, T.SIZE["sub"])
        elif kind == "code":
            made, h = _code_el(x, y, w, block, ctx, max(room - (y - y0), 1.0))
        elif kind == "app":
            made = _app_el(x, y, w, block, ctx)
            h = max(e["h"] for e in made)
        elif kind == "table":   # an appendix table (sources)
            made, h = _table_els(x, y, w, room - (y - y0), block, ctx)
        else:
            made, h = [], 0
        els += made
        y += h + 0.18
    flush_text()
    return els, y - y0 - 0.12


def _two_columns(slide: dict, blocks: list[dict], ctx: dict):
    items = [i for b in blocks if b["type"] == "bullets" for i in b["items"]]
    half = math.ceil(len(items) / 2)
    for column, chunk in enumerate((items[:half], items[half:])):
        x, y, w, h = T.placeholder("two_column", "body", column + 1)
        made, _ = fit_paras(lambda s: _text_paras({"type": "bullets", "items": chunk}, s, ctx), w, h,
                            (T.SIZE["body"], 17, T.SIZE["body_min"]))
        slide["elements"].append(text_el(x, y, w, h, made, f"column {column + 1}", placeholder=("body", column + 1)))


# ---- tables ----------------------------------------------------------------------------------------------------

def table_measure(columns: list, rows: list, numeric: list | None, width: float, size: float,
                  max_lines: int = 3, *, assignments=False) -> tuple[list[float], list[float], list[list[list[str]]]]:
    """(column widths, row heights, wrapped lines of every cell) of a table `width` inches wide at `size` points.
    A column's natural width is its widest cell (3.4 in at most); each gets at least its longest word; the rest of
    the width goes to the columns that want more. A cell keeps at most `max_lines` lines (… after)."""
    grid = [[slides._cell(c) for c in columns]] + [[slides._cell(v) for v in r] for r in rows]
    inset = 2 * CELL_INSET
    natural, least = [], []
    for i in range(len(columns)):
        texts = [row[i] if i < len(row) else "" for row in grid]
        bold = [True] + [False] * (len(texts) - 1)
        longest = max(sm.width(t, size, b) for t, b in zip(texts, bold)) / PT + inset
        word = max(sm.width(wd, size, b) for t, b in zip(texts, bold) for wd in (t.split() or [""])) / PT + inset
        natural.append(min(longest, 3.4))
        least.append(min(max(word, 0.45), 2.2, longest))
    if assignments and len(columns) == 3:
        # The eye can follow a team's row across pages without searching for the deadline again.
        cols = [width * fraction for fraction in (.22, .32, .46)]
    elif sum(natural) <= width:
        cols = [width * n / sum(natural) for n in natural]
    elif sum(least) >= width:
        cols = [width * l / sum(least) for l in least]
    else:
        want = [n - l for n, l in zip(natural, least)]
        spare = width - sum(least)
        cols = [l + spare * wd / (sum(want) or 1) for l, wd in zip(least, want)]
    heights, wrapped = [], []
    for r, row in enumerate(grid):
        cells = []
        for i, w in enumerate(cols):
            text = row[i] if i < len(row) else ""
            lines = sm.wrap(text, (w - inset) * PT, size, r == 0)
            if len(lines) > max_lines:
                lines = lines[:max_lines]
                lines[-1] = sm.cut_to(lines[-1] + "…", (w - inset) * PT, size, r == 0)
            cells.append(lines)
        wrapped.append(cells)
        n = max(len(c) for c in cells) if cells else 1
        heights.append(n * size * sm.LINE / PT + 2 * 0.045 + 0.02)
    return cols, heights, wrapped


def table_fit(columns, rows, numeric=None, width=T.CONTENT_W, height=T.BODY_H - 0.45):
    """(size, widths, heights, lines, fits): the largest size from 14 down to 11 pt at which the table fits."""
    for size in (T.SIZE["table"], 13, 12, T.SIZE["table_min"]):
        cols, heights, lines = table_measure(columns, rows, numeric, width, size)
        if sum(heights) <= height + 1e-6:
            return size, cols, heights, lines, True
    return size, cols, heights, lines, False


def _table_width(columns, rows) -> float:
    """Full width from four columns; a narrow table keeps its natural width (55 % of the body at least)."""
    if len(columns) >= 4:
        return T.CONTENT_W
    size = T.SIZE["table"]
    natural = 0.0
    for i, c in enumerate(columns):
        texts = [slides._cell(c)] + [slides._cell(r[i]) for r in rows if i < len(r)]
        natural += min(max(sm.width(t, size, True) for t in texts) / PT + 2 * CELL_INSET, 3.4)
    return min(T.CONTENT_W, max(natural * 1.3, T.CONTENT_W * .55))


def _table_els(x, y, w, room, block: dict, ctx: dict, *, feature=False) -> tuple[list[dict], float]:
    p = ctx["p"]
    columns, rows = block["columns"], block["rows"]
    numeric = block.get("numeric") or slides._numeric_columns(columns, rows)
    width = min(w, _table_width(columns, rows))
    size, cols, heights, lines, fits = table_fit(columns, rows, numeric, width, room)
    if feature and 0 < len(rows) <= (8 if block.get("technical") else 5) and 1 < len(columns) <= 5:
        for candidate in (20, 18, 16):
            grid, sizes, wrapped = table_measure(columns, rows, numeric, w, candidate,
                                                 assignments=block.get("assignments", False))
            minimum = min(.84, (room - .4) / len(sizes))
            sizes = [max(h, minimum) for h in sizes]
            if sum(sizes) <= room - .2 and max(map(max, (map(len, r) for r in wrapped))) <= 2:
                size, cols, heights, lines = candidate, grid, sizes, wrapped
                break
    cells = []
    for r, row_lines in enumerate(lines):
        row = []
        for c, cell_lines in enumerate(row_lines):
            head = r == 0
            fill = p["head_fill"] if head else (p["zebra"] if r % 2 == 0 else p["paper"])
            colour = p["head_ink"] if head else p["ink"]
            align = "right" if numeric[c] else "left"
            row.append({"paras": [para([{"text": "\n".join(cell_lines), "size": size, "color": colour, "bold": head,
                                         "italic": False, "mono": False}], align)],
                        "fill": fill, "anchor": "middle", "inset": CELL_INSET, "inset_v": 0.045})
        cells.append(row)
    total_h = sum(heights)
    el = {"kind": "table", "x": x, "y": y, "w": sum(cols), "h": total_h, "cols": cols, "rows": heights,
          "cells": cells, "header_rows": 1, "line": p["rule"], "name": "tbl:table", "role": "table", "rules_only": True,
          "alt": f"표: {', '.join(str(c) for c in columns[:8])} · {len(rows)}행", "size": size}
    return [el], total_h


def _table(slide: dict, model: dict, ctx: dict):
    p = ctx["p"]
    _title(slide, model, ctx)
    block = model["blocks"][0]
    x, y, w, h = T.placeholder("table", "tbl")
    lead = _lead(slide, model, ctx)
    y, h = y + lead, h - lead
    els, used = _table_els(x, y, w, h, block, ctx, feature=True)
    if els[0]["size"] > T.SIZE["table"]:
        y += max(0, h - used) * .35
        els[0]["y"] = y
    els[0]["placeholder"] = ["tbl", 13]
    slide["elements"] += els
    words = " · ".join(t for t in (block.get("summary"), block.get("note")) if t)
    if words:
        cx, cy, cw, chh = T.placeholder("table", "body", 14)
        made, _ = fit_paras(lambda s: [para(runs(words, s, p["muted"], ctx, markdown=False))], cw, chh + 0.25,
                            (T.SIZE["caption"], 11, 10))
        slide["elements"].append(text_el(cx, min(y + used + 0.1, cy), cw, chh + 0.25 if y + used + 0.1 < cy else chh,
                                         made, "caption:table", role="caption", placeholder=("body", 14)))


# ---- charts ----------------------------------------------------------------------------------------------------

def _unit(spec: dict) -> str:
    said = [str(spec.get("title", "")), *(str(s.get("name", "")) for s in spec.get("series") or [])]
    if any(re.search(r"\(원\)|원\)|\b원$|\(₩\)|KRW", t) for t in said):
        return "원"
    if any(re.search(r"\(%\)|%\)|비율|률\b", t) for t in said[1:]) and all(
            re.search(r"%|비율|률", t) for t in said[1:] if t):
        return "%"
    return ""


def _finite(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def chart_model(spec: dict, ctx: dict) -> dict:
    """The native chart of a spec: kind (long labels turn bars sideways), ≤ 6 slices + 기타 for a pie or donut,
    labels only when ≤ 12 points, legend only from two series, a number format with its unit, axis titles."""
    p = ctx["p"]
    colours = T.series(ctx["template"])
    kind = str(spec.get("type") or "bar")
    kind = {"column": "bar", "barh": "hbar", "stack": "stacked", "stacked_bar": "stacked", "doughnut": "donut"}.get(kind, kind)
    if kind not in ("bar", "hbar", "stacked", "line", "area", "pie", "donut", "scatter"):
        kind = "bar"
    labels = [slides._cut(slides.strip_marks(str(v)), 80) for v in spec.get("x") or []]
    series = [s for s in spec.get("series") or [] if isinstance(s, dict)][:8]
    values = []
    for s in series:
        got = [_finite(v) for v in (s.get("values") or [])[:len(labels)]]
        values.append(got + [None] * (len(labels) - len(got)))
    if kind in ("pie", "donut") and len(series) != 1:
        kind = "stacked" if len(series) > 1 else "bar"
    if kind == "stacked" and len(series) < 2:
        kind = "bar"
    point_colors = None
    if kind in ("pie", "donut"):
        labels, folded, count = chart_spec_layer.fold(labels, [max(0, v or 0) for v in values[0]])
        values = [folded]
        point_colors = [colours[i % len(colours)] for i in range(len(labels))]
        if count or spec.get("folded"):
            point_colors[-1] = p["axis"]
    if kind == "bar" and labels and max(sm.width(l, 12) for l in labels) > 1.1 * PT and len(labels) <= 15:
        kind = "hbar"
    unit = _unit(spec)
    every = [v for got in values for v in got if v is not None]
    whole = all(float(v).is_integer() for v in every)
    fmt = ("#,##0" if whole else "#,##0.0#") + ('"원"' if unit == "원" else '"%"' if unit == "%" else "")
    points = len(labels) * len(values)
    names = [slides.strip_marks(str(s.get("name", ""))) for s in series]
    xv = None
    if kind == "scatter":
        xv = [_finite(v) for v in (spec.get("xv") or [])] or [_finite(slides._number(v)) for v in spec.get("x") or []]
    out = {"type": kind, "title": "", "categories": labels,
           "series": [{"name": n or f"계열 {i + 1}", "values": v, "color": colours[i % len(colours)], **({"xv": xv} if xv else {})}
                      for i, (n, v) in enumerate(zip(names, values))],
           "number_format": fmt, "labels": (points <= 12 and kind not in ("stacked", "area", "scatter")) or kind in ("pie", "donut"),
           "legend": len(values) >= 2, "x_title": slides._cut(str(spec.get("xname") or spec.get("x_title") or ""), 40),
           "y_title": "" if kind in ("pie", "donut") else (unit if len(names) > 1 or not names[0] else slides._cut(names[0], 40)),
           "ink": p["ink"], "muted": p["muted"], "grid": p["grid"], "paper": p["paper"]}
    if point_colors:
        out["point_colors"] = point_colors
    return out


def _chart(slide: dict, model: dict, ctx: dict):
    p = ctx["p"]
    block = model["blocks"][0]
    spec = block.get("spec") or {}
    if not model.get("title") and spec.get("title"):
        model = {**model, "title": spec["title"]}
        slide["title"] = slides.strip_marks(spec["title"])
    _title(slide, model, ctx)
    x, y, w, h = T.placeholder("chart", "chart")
    lead = _lead(slide, model, ctx)
    y, h = y + lead, h - lead
    chart = chart_model(spec, ctx)
    if not chart["categories"] or not any(v is not None for s in chart["series"] for v in s["values"]):
        slide["elements"].append(_message_box(x + 2, y + 1.2, w - 4, 1.4, "그릴 수 있는 숫자가 없어 차트를 넣지 못했습니다(값은 노트에).", ctx))
        return
    title = slides.strip_marks(spec.get("title") or "")
    slide["elements"].append({"kind": "chart", "x": x, "y": y, "w": w, "h": h, "chart": chart, "name": "chart",
                              "role": "chart", "placeholder": ["chart", 13],
                              "alt": f"차트: {title or slide['title']} · {len(chart['categories'])}개 항목, "
                                     f"계열 {', '.join(s['name'] for s in chart['series'])}"})
    if block.get("note"):
        cx, cy, cw, chh = T.placeholder("chart", "body", 14)
        slide["elements"].append(text_el(cx, cy, cw, chh, [para(runs(block["note"], T.SIZE["caption"], p["muted"], ctx,
                                                                     markdown=False))],
                                         "caption:chart", role="caption", placeholder=("body", 14)))


# ---- KPI tiles -------------------------------------------------------------------------------------------------

def kpi_value(value, unit: str = "") -> str:
    """12.3억, 1,234만, 98.5 — Korean large-number units, then the unit (원, %, 건 stick to the number)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        v = float(value)
        for size, word in ((1e12, "조"), (1e8, "억"), (1e4, "만")):
            if abs(v) >= size and unit in ("원", "명", "건", "개", ""):
                shown = f"{v / size:,.1f}".rstrip("0").rstrip(".")
                return f"{shown}{word}{unit}" if unit else f"{shown}{word}"
        text = f"{int(v):,}" if v.is_integer() else f"{v:,.2f}".rstrip("0").rstrip(".")
    else:
        text = str(value)
    if not unit:
        return text
    return f"{text}{unit}" if unit in ("원", "%", "건", "명", "개", "회", "배", "점") or len(unit) <= 1 else f"{text} {unit}"


def _kpi(slide: dict, model: dict, ctx: dict):
    p = ctx["p"]
    _title(slide, model, ctx)
    items = model["blocks"][0]["items"][:slides.MAX_KPI]
    n = len(items)
    per_row = n if n <= 4 else math.ceil(n / 2)
    rows = math.ceil(n / per_row)
    gap = T.GUTTER * 2
    tile_w = (T.CONTENT_W - gap * (per_row - 1)) / per_row
    tile_h = 2.1 if rows == 1 else 1.85
    top = T.BODY_Y + (0.5 if rows == 1 else 0.1) + _lead(slide, model, ctx)
    for i, item in enumerate(items):
        r, c = divmod(i, per_row)
        x = T.MARGIN + c * (tile_w + gap)
        y = top + r * (tile_h + gap)
        value = kpi_value(item.get("value"), item.get("unit", ""))
        inner = tile_w - 0.5
        size = T.SIZE["kpi"]
        while size > T.SIZE["kpi_min"] and sm.width(value, size, True) > inner * PT:
            size -= 2
        if sm.width(value, size, True) > inner * PT:
            value = sm.cut_to(value, inner * PT, size, True)
        paras = [para(runs(item.get("label") or "", T.SIZE["kpi_label"], p["muted"], ctx, markdown=False), space_after=6),
                 para([{"text": value, "size": size, "color": p["ink"], "bold": True, "italic": False, "mono": False}],
                      space_after=4, line_spacing=1.1)]
        delta = str(item.get("delta") or "")
        if delta:
            up = not delta.strip().startswith(("-", "−", "▼"))
            mark = "▲ " if up and not delta.startswith("▲") else "▼ " if not up and not delta.startswith("▼") else ""
            paras.append(para([{"text": mark + delta.lstrip("▲▼ "), "size": T.SIZE["kpi_label"],
                                "color": p["good"] if up else p["bad"], "bold": True, "italic": False, "mono": False}]))
        slide["elements"].append(shape_el("roundRect", x, y, tile_w, tile_h, f"kpi {i + 1}", fill=p["card"],
                                          radius=0.12, paras=paras, anchor="middle", inset=0.25, role="body"))
    words = model["blocks"][0].get("note")
    if words:
        x, y, w, h = T.placeholder("kpi", "body", 1)
        slide["elements"].append(text_el(x, y, w, h, [para(runs(words, T.SIZE["small"], p["muted"], ctx))], "kpi-note",
                                         placeholder=("body", 1)))


# ---- pictures --------------------------------------------------------------------------------------------------

def _picture_data(block: dict, ctx: dict):
    """(bytes, ext, w, h) of an image block: an SVG made a PNG (svgraster), or the entry's picture; None if not."""
    if "svg" in block:
        try:
            from . import svgraster

            data, w, h = svgraster.rasterise(block["svg"], max_side=1800, background="#ffffff")
            return data, "png", w, h
        except Exception:
            return None
    reader = ctx.get("pictures")
    if reader is None:
        return None
    try:
        return slides._picture_bytes(reader(block.get("ref") or {}))
    except Exception:  # a reader that fails is a picture that cannot be read, not a failed file
        return None


def _image(slide: dict, model: dict, ctx: dict):
    p = ctx["p"]
    _title(slide, model, ctx)
    blocks = model["blocks"]
    x, y, w, h = T.placeholder("image", "pic")
    lead = _lead(slide, model, ctx)
    y, h = y + lead, h - lead
    if len(blocks) == 1:
        cells = [(x, y, w, h - 0.05)]
    else:
        per_row = 2 if len(blocks) in (2, 4) else 3
        rows = math.ceil(len(blocks) / per_row)
        gap = T.GUTTER * 2
        cw = (w - gap * (per_row - 1)) / per_row
        ch = (T.BODY_H - lead - gap * (rows - 1)) / rows - 0.42
        cells = [(x + (i % per_row) * (cw + gap), y + (i // per_row) * (ch + 0.42 + gap), cw, ch)
                 for i in range(len(blocks))]
    for i, (block, (cx, cy, cw, ch)) in enumerate(zip(blocks, cells)):
        alt = slides._clean(slides._cut(str(block.get("alt") or "그림"), 200))
        got = _picture_data(block, ctx)
        if got is None:
            what = "SVG 그림을 그리지 못했습니다(원본은 노트에)" if "svg" in block else f"사진을 읽지 못해 넣지 못했습니다: {alt}"
            slide["elements"].append(_message_box(cx + cw * .15, cy + ch * .3, cw * .7, max(ch * .35, 0.9), what, ctx))
            if "svg" in block:
                slide["notes"] = "\n\n".join(x_ for x_ in (slide.get("notes"), f"SVG 원본:\n{slides._cut(block['svg'], 6000)}") if x_)
            continue
        data, ext, pw, ph = got
        scale = min(cw / pw, ch / ph)
        dw, dh = pw * scale, ph * scale
        el = {"kind": "picture", "x": cx + (cw - dw) / 2, "y": cy, "w": dw, "h": dh, "data": data, "ext": ext,
              "px": [pw, ph], "name": f"picture {i + 1}", "alt": alt, "role": "picture"}
        slide["elements"].append(el)
        caption = block.get("caption") or alt
        if len(blocks) == 1:
            bx, by, bw, bh = T.placeholder("image", "body", 14)
            slide["elements"].append(text_el(bx, min(cy + dh + 0.08, by), bw, bh,
                                             [para(runs(caption, T.SIZE["caption"], p["soft"], ctx, markdown=False), "center")],
                                             "caption:picture", role="caption", placeholder=("body", 14)))
        else:
            slide["elements"].append(text_el(cx, cy + dh + 0.05, cw, 0.36,
                                             [para(runs(sm.cut_to(caption, cw * PT * 2 - 12, T.SIZE["caption"]),
                                                        T.SIZE["caption"], p["soft"], ctx, markdown=False), "center")],
                                             f"caption:picture {i + 1}", role="caption"))


# ---- diagrams --------------------------------------------------------------------------------------------------

SITES_OF = ("top", "left", "bottom", "right")


def _side(point, box) -> str:
    x, y = point
    left, top, w, h = box
    gaps = {"top": abs(y - top), "bottom": abs(y - (top + h)), "left": abs(x - left), "right": abs(x - (left + w))}
    return min(gaps, key=gaps.get)


def _site_point(box, side):
    left, top, w, h = box
    return {"top": (left + w / 2, top), "bottom": (left + w / 2, top + h), "left": (left, top + h / 2),
            "right": (left + w, top + h / 2)}[side]


def _snap(points: list, a_box, b_box) -> tuple[list, str, str]:
    """The route with its ends moved to the middle of the sides they leave and enter (where PowerPoint's
    connection sites are), kept at right angles."""
    pts = [list(pt) for pt in points]
    sa, sb = _side(pts[0], a_box), _side(pts[-1], b_box)
    p0, pn = _site_point(a_box, sa), _site_point(b_box, sb)
    if len(pts) == 2:
        if sa in ("top", "bottom") and sb in ("top", "bottom"):
            mid = (p0[1] + pn[1]) / 2
            pts = [p0, (p0[0], mid), (pn[0], mid), pn] if abs(p0[0] - pn[0]) > 1e-6 else [p0, pn]
        elif sa in ("left", "right") and sb in ("left", "right"):
            mid = (p0[0] + pn[0]) / 2
            pts = [p0, (mid, p0[1]), (mid, pn[1]), pn] if abs(p0[1] - pn[1]) > 1e-6 else [p0, pn]
        else:
            pts = [p0, (pn[0], p0[1]), pn] if sa in ("left", "right") else [p0, (p0[0], pn[1]), pn]
        return [tuple(q) for q in pts], sa, sb
    pts[0] = list(p0)
    pts[-1] = list(pn)
    if sa in ("top", "bottom"):
        pts[1][0] = p0[0]
    else:
        pts[1][1] = p0[1]
    if sb in ("top", "bottom"):
        pts[-2][0] = pn[0]
    else:
        pts[-2][1] = pn[1]
    out = []
    for q in pts:   # drop points that no longer turn
        q = (round(q[0], 4), round(q[1], 4))
        if out and abs(out[-1][0] - q[0]) < 1e-6 and abs(out[-1][1] - q[1]) < 1e-6:
            continue
        if len(out) >= 2 and ((abs(out[-2][0] - out[-1][0]) < 1e-6 and abs(out[-1][0] - q[0]) < 1e-6)
                              or (abs(out[-2][1] - out[-1][1]) < 1e-6 and abs(out[-1][1] - q[1]) < 1e-6)):
            out[-1] = q
            continue
        out.append(q)
    return out, sa, sb


class _Canvas:
    """px of a scene to inches on the slide."""

    def __init__(self, scene, box):
        left, top, right, bottom = diagram_svg.bounds(scene)
        self.left, self.top = left - diagram_svg.PAD / 2, top - diagram_svg.PAD / 2
        width, height = right - left + diagram_svg.PAD, bottom - top + diagram_svg.PAD
        bx, by, bw, bh = box
        self.s = min(bw / max(width, 1), bh / max(height, 1), slides.DIAGRAM_MAX_SCALE)
        self.x0 = bx + (bw - width * self.s) / 2
        self.y0 = by + max(0.0, (bh - height * self.s) / 2) * .4
        self.w, self.h = width * self.s, height * self.s

    def x(self, v):
        return self.x0 + (v - self.left) * self.s

    def y(self, v):
        return self.y0 + (v - self.top) * self.s

    def d(self, v):
        return v * self.s

    def pt(self, px):
        """Points of `px` text: the scale's, never under the diagram minimum."""
        return max(DIAGRAM_TEXT_MIN, round(px * self.s * PT * 2) / 2)

    def line_pt(self, px):
        return max(0.75, round(px * self.s * PT * 4) / 4)


def _look_colour(ctx, name: str, key: str):
    look = diagram_svg.LOOKS.get(name, {})
    value = look.get(key)
    if not value or value == "none":
        return None
    return ctx["colours"].get(value)


def _dash_of(name: str):
    dash = diagram_svg.LOOKS.get(name, {}).get("dash")
    if not dash:
        return None
    return "dot" if dash == diagram_svg.LOOKS["ln-dot"].get("dash") else "dash"


NODE_SHAPE = {"box": "roundRect", "round": "roundRect", "pill": "pill", "sub": "predefined", "diamond": "diamond",
              "circle": "ellipse", "start": "ellipse", "end": "ellipse", "can": "can", "fold": "foldedCorner",
              "ext": "roundRect", "state": "roundRect", "entity": "rect"}


def _node_els(key: str, node: dict, cv: _Canvas, ctx: dict, ident: str) -> list[dict]:
    p = ctx["p"]
    shape = node["shape"]
    look = node["look"]
    if shape == "ext":
        look = f"{look}-x" if not look.endswith("-x") else look
    if shape == "fold" and look == "box":
        look = "note"
    fill, line = _look_colour(ctx, look, "fill"), _look_colour(ctx, look, "stroke")
    x, y, w, h = cv.x(node["x"]), cv.y(node["y"]), cv.d(node["w"]), cv.d(node["h"])
    radius = {"round": min(h / 2, cv.d(20)), "state": cv.d(8), "box": cv.d(6), "ext": cv.d(6)}.get(shape)
    name_colour = ctx["colours"].get(diagram_svg.LOOKS["name"]["fill"], p["ink"])
    sub_colour = ctx["colours"].get(diagram_svg.LOOKS["sub"]["fill"], p["muted"])
    paras = []
    if shape == "entity":
        paras.append(para([{"text": node["label"], "size": cv.pt(13), "color": name_colour, "bold": True,
                            "italic": False, "mono": False}], space_after=2))
        for row in node["fields"]:
            paras.append(para([{"text": row, "size": cv.pt(11), "color": sub_colour, "bold": False, "italic": False,
                                "mono": True}]))
    elif shape not in ("start", "end"):
        for row in node["name_lines"]:
            if row:
                paras.append(para([{"text": row, "size": cv.pt(13), "color": name_colour, "bold": True,
                                    "italic": False, "mono": False}], "center", line_spacing=1.15))
        for row in node["note_lines"]:
            paras.append(para([{"text": row, "size": cv.pt(12), "color": sub_colour, "bold": False, "italic": False,
                                "mono": False}], "center", line_spacing=1.15))
    if shape == "start":
        fill, line = ctx["colours"]["ink"], None
    elif shape == "end":
        fill, line = ctx["colours"]["paper"], ctx["colours"]["ink"]
    if shape in ("box", "round", "pill", "ext", "state", "entity"):
        # The layout counted label widths from the East Asian width table; the face on this machine (맑은 고딕 is wider)
        # may need more. Widen the box a little round its centre (up to 25 %) so a label does not wrap into a second line.
        need = max((sm.width(r["text"], r["size"], r["bold"], r["mono"]) for pr in paras for r in pr["runs"]), default=0)
        want = need / PT * 1.02 + 0.08 + 0.02
        if want > w:
            grown = min(want, w * 1.25)
            x, w = x - (grown - w) / 2, grown
    el = shape_el(NODE_SHAPE.get(shape, "roundRect"), x, y, w, h, f"dg:node {key}"[:60], fill=fill, line=line,
                  line_w=cv.line_pt(diagram_svg.LOOKS.get(look, {}).get("sw", 1)), dash=_dash_of(look), radius=radius,
                  paras=paras, anchor="top" if shape == "entity" else "middle", inset=0.04, ident=ident)
    el["role"] = "diagram"
    out = [el]
    if shape == "end":   # the inner dot of an end state
        r = min(w, h) * .28
        out.append(shape_el("ellipse", x + w / 2 - r, y + h / 2 - r, 2 * r, 2 * r, "dg:end-dot", fill=ctx["colours"]["ink"],
                            role="diagram"))
    return out


def _label_el(rows: list[str], cx: float, cy: float, cv: _Canvas, ctx: dict, name: str, look: str = "lbl") -> dict:
    p = ctx["p"]
    size = cv.pt(diagram_svg.LOOKS.get(look, diagram_svg.LOOKS["lbl"])["size"])
    colour = ctx["colours"].get(diagram_svg.LOOKS.get(look, {}).get("fill", "soft"), p["muted"])
    w = max(sm.width(r, size) for r in rows) / PT + 0.1
    h = len(rows) * size * 1.15 / PT + 0.04
    return text_el(cx - w / 2, cy - h / 2, w, h, [para([{"text": r, "size": size, "color": colour, "bold": False,
                                                        "italic": False, "mono": False}], "center", line_spacing=1.15)
                                                  for r in rows], name, role="diagram", anchor="middle", inset=0.02,
                   fill=p["label_fill"])


def _legend_els(entries: list, cv: _Canvas, ctx: dict, box) -> tuple[list[dict], float]:
    """A small key under the drawing: the box shapes and line styles it uses (from two kinds on)."""
    if not entries:
        return [], 0
    p = ctx["p"]
    size = T.SIZE["caption"]
    x = box[0]
    y = box[1] + box[3] - 0.3
    out = []
    for what, name, words in entries:
        if what == "line":
            out.append({"kind": "line", "x": x, "y": y + 0.12, "w": 0.4, "h": 0, "x1": x, "y1": y + 0.15, "x2": x + 0.4,
                        "y2": y + 0.15, "color": ctx["colours"]["muted"], "width": 1.25,
                        "dash": {"dashed": "dash", "dotted": "dot"}.get(name), "head": False, "tail": True,
                        "name": f"dg:legend line {name}", "role": "diagram"})
        else:
            shape = {"decision": "diamond", "data": "can", "actor": "pill", "note": "foldedCorner"}.get(name, "roundRect")
            out.append(shape_el(shape, x, y, 0.4, 0.3, f"dg:legend {name}", fill=ctx["colours"]["node"],
                                line=ctx["colours"]["ink"], line_w=0.75, dash="dash" if name == "external" else None,
                                radius=0.05, role="diagram"))
        tw = sm.width(words, size) / PT + 0.1
        out.append(text_el(x + 0.48, y, tw, 0.3, [para([{"text": words, "size": size, "color": p["muted"], "bold": False,
                                                          "italic": False, "mono": False}])],
                           f"dg:legend text {name}", role="diagram", anchor="middle"))
        x += 0.48 + tw + 0.3
    return out, 0.4


def diagram_elements(scene, box, ctx: dict, alt: str) -> dict:
    """A scene as one group of native shapes: nodes by role, connectors glued to their connection sites, labels
    on white, groups and swimlane bands under them, a legend from two kinds; sequence diagrams as lifelines,
    activation bars, messages and frames."""
    model = scene.model
    legend = model.get("legend") or []
    bx, by, bw, bh = box
    draw_box = (bx, by, bw, bh - (0.45 if legend else 0))
    cv = _Canvas(scene, draw_box)
    if model.get("sequence"):
        children = _sequence_els(model["sequence"], cv, ctx)
    elif model.get("nodes"):
        children = _graph_els(model, cv, ctx)
    else:
        children = _primitive_els(scene, cv, ctx)
    if legend:
        made, _ = _legend_els(legend, cv, ctx, (cv.x0, by, bw, bh))
        children += made
    xs = [c["x"] for c in children] + [c["x"] + c["w"] for c in children]
    ys = [c["y"] for c in children] + [c["y"] + c["h"] for c in children]
    return {"kind": "group", "x": min(xs), "y": min(ys), "w": max(xs) - min(xs), "h": max(ys) - min(ys),
            "children": children, "name": "dg:diagram", "alt": alt, "role": "diagram", "scale": cv.s}


def _graph_els(model: dict, cv: _Canvas, ctx: dict) -> list[dict]:
    p = ctx["p"]
    out = []
    for i, g in enumerate(model.get("groups") or []):
        line = _look_colour(ctx, g["look"], "stroke")
        out.append(shape_el("roundRect", cv.x(g["x"]), cv.y(g["y"]), cv.d(g["w"]), cv.d(g["h"]), f"dg:bg group {i + 1}",
                            fill=_look_colour(ctx, g["look"], "fill"), line=line, line_w=0.75, radius=cv.d(8),
                            role="diagram"))
        if g.get("name"):
            size = max(T.SIZE["caption"], cv.pt(11))
            out.append(text_el(cv.x(g["x"]) + 0.08, cv.y(g["y"]) + 0.03, max(cv.d(g["w"]) - 0.16, 0.5),
                               size * 1.25 / PT + 0.04,
                               [para([{"text": g["name"], "size": size, "color": p["muted"], "bold": True,
                                       "italic": False, "mono": False}])], f"dg:group label {i + 1}", role="diagram",
                               inset=0.02))
    ids, boxes = {}, {}
    nodes = []
    for n, (key, node) in enumerate(model["nodes"].items()):
        ident = f"n{n}"
        ids[key] = ident
        made = _node_els(key, node, cv, ctx, ident)
        boxes[key] = (made[0]["x"], made[0]["y"], made[0]["w"], made[0]["h"])
        nodes += made
    edges = []
    for i, e in enumerate(model["edges"]):
        pts = [(cv.x(x), cv.y(y)) for x, y in e["points"]]
        look = e["look"]
        colour = _look_colour(ctx, look, "stroke") or p["muted"]
        el = {"kind": "connector", "color": colour, "width": cv.line_pt(diagram_svg.LOOKS[look]["sw"] * 1.25),
              "dash": _dash_of(look), "head": e["start"] == "head", "tail": e["end"] == "head",
              "name": f"dg:edge {i + 1}", "role": "diagram", "begin": None, "end": None}
        if e["a"] != e["b"] and e["a"] in boxes and e["b"] in boxes:
            pts, sa, sb = _snap(pts, boxes[e["a"]], boxes[e["b"]])
            el["begin"], el["end"] = [ids[e["a"]], sa], [ids[e["b"]], sb]
        else:
            el["name"] += " free"
        el["points"] = [list(q) for q in pts]
        xs, ys = [q[0] for q in pts], [q[1] for q in pts]
        el.update({"x": min(xs), "y": min(ys), "w": max(xs) - min(xs), "h": max(ys) - min(ys)})
        if e["end"] == "cross":
            tx, ty = pts[-1]
            el_cross = text_el(tx - 0.1, ty - 0.12, 0.2, 0.24, [para([{"text": "✕", "size": 10, "color": colour,
                                                                     "bold": True, "italic": False, "mono": False}], "center")],
                               f"dg:cross {i + 1}", role="diagram", anchor="middle", inset=0)
            edges.append(el_cross)
        edges.append(el)
    labels = []
    for j, lab in enumerate(model.get("labels") or []):
        labels.append(_label_el(lab["rows"], cv.x(lab["x"] + lab["w"] / 2), cv.y(lab["y"] + lab["h"] / 2), cv, ctx,
                                f"dg:label {j + 1}", lab.get("look", "lbl")))
    return out + edges + nodes + labels


def _sequence_els(lay: dict, cv: _Canvas, ctx: dict) -> list[dict]:
    p = ctx["p"]
    c = ctx["colours"]
    out = []
    for i, (x, top, w, h, name, text) in enumerate(lay["frames"]):
        out.append(shape_el("rect", cv.x(x), cv.y(top), cv.d(w), cv.d(h), f"dg:bg frame {i + 1}", fill=c["wash"],
                            line=c["rule2"], line_w=0.75, role="diagram"))
        if not name:   # `rect`: a plain zone, no operator tab
            continue
        operator = diagram_svg.SEQ_KIND.get(name, name.upper())
        size = max(T.SIZE["caption"], cv.pt(11))
        tab_w = sm.width(operator, size, True) / PT + 0.16
        out.append(shape_el("rect", cv.x(x), cv.y(top), tab_w, size * 1.3 / PT + 0.04, f"dg:frame tab {i + 1}",
                            fill=c["paper"], line=c["rule2"], line_w=0.75, role="diagram",
                            paras=[para([{"text": operator, "size": size, "color": c["soft"], "bold": True,
                                          "italic": False, "mono": False}], "center")], inset=0.02))
        words = f"{name} [{text}]" if text else name
        out.append(text_el(cv.x(x) + tab_w + 0.08, cv.y(top), max(cv.d(w) - tab_w - 0.16, 0.5), size * 1.3 / PT + 0.04,
                           [para([{"text": words, "size": size, "color": c["soft"], "bold": False, "italic": False,
                                   "mono": False}])], f"dg:frame label {i + 1}", role="diagram", anchor="middle",
                           inset=0.02))
    xs, box, tall, bottom = lay["xs"], lay["box"], lay["tall"], lay["bottom"]
    for key in lay["keys"]:
        out.append({"kind": "line", "x": cv.x(xs[key]), "y": cv.y(tall), "w": 0, "h": cv.d(bottom - tall),
                    "x1": cv.x(xs[key]), "y1": cv.y(tall), "x2": cv.x(xs[key]), "y2": cv.y(bottom), "color": c["rule2"],
                    "width": 1.0, "dash": "dash", "head": False, "tail": False, "name": f"dg:lifeline {key}"[:60],
                    "role": "diagram"})
    for i, bar in enumerate(lay["bars"]):
        out.append(shape_el("rect", cv.x(bar["x"]), cv.y(bar["y"]), max(cv.d(bar["w"]), 0.1), cv.d(bar["h"]),
                            f"dg:activation {i + 1}", fill=c["node"], line=c["ink"], line_w=0.75, role="diagram"))
    for i, key in enumerate(lay["keys"]):
        paras = [para([{"text": row, "size": cv.pt(13), "color": c["ink"], "bold": True, "italic": False, "mono": False}],
                      "center", line_spacing=1.15) for row in lay["heads"][key]]
        actor = key in lay.get("actors", ())   # an actor: a pill, as the SVG rounds it
        out.append(shape_el("pill" if actor else "roundRect", cv.x(xs[key] - box / 2), cv.y(0), cv.d(box), cv.d(tall),
                            f"dg:node {key}"[:60], fill=c["node"], line=c["ink"], line_w=0.75,
                            radius=cv.d(tall / 2 if actor else 6), paras=paras, inset=0.04, ident=f"p{i}",
                            role="diagram"))
    for j, entry in enumerate(lay["body"]):
        if entry[0] == "message":
            m = lay["messages"][entry[1]]
            pts = [[cv.x(x), cv.y(y)] for x, y in m["points"]]
            colour = _look_colour(ctx, m["look"], "stroke") or p["muted"]
            xs_, ys_ = [q[0] for q in pts], [q[1] for q in pts]
            out.append({"kind": "connector", "points": pts, "begin": None, "end": None, "color": colour, "width": 1.25,
                        "dash": _dash_of(m["look"]), "head": m.get("start") == "head",
                        "tail": "open" if m["end"] == "open" else m["end"] == "head",
                        "name": f"dg:message {entry[1] + 1} free", "role": "diagram", "x": min(xs_), "y": min(ys_),
                        "w": max(xs_) - min(xs_), "h": max(ys_) - min(ys_)})
            if m["end"] == "cross":
                tx, ty = pts[-1]
                out.append(text_el(tx - 0.1, ty - 0.12, 0.2, 0.24, [para([{"text": "✕", "size": 10, "color": colour,
                                                                         "bold": True, "italic": False, "mono": False}],
                                                                       "center")], f"dg:cross m{j}", role="diagram",
                                   anchor="middle", inset=0))
            _, x, top, rows, look, lstep, anchor = m["words"]
            if rows:
                h = len(rows) * lstep + 2
                w = max(diagram_svg.measure(r, diagram_svg.LOOKS[look]["size"]) for r in rows) + 8
                cx = x if anchor == "middle" else x - 4 + w / 2
                # Sequence messages already have explicit line breaks. A second automatic wrap in Office
                # can put a short mixed-script message on top of its own arrow.
                label = _label_el(rows, cv.x(cx), cv.y(top + h / 2), cv, ctx, f"dg:label m{entry[1] + 1}", look)
                pad = min(label["w"] * .06, .10)
                label.update(x=label["x"] - pad, w=label["w"] + pad * 2, wrap=False)
                out.append(label)
            if m.get("tag"):   # autonumber: the number in a ring where the message leaves
                at_x, at_y = m["points"][0]
                size = max(T.SIZE["diagram_min"], cv.pt(11))
                # the words sit in the ring's inscribed square (0.707 of its width), as PowerPoint and the preview put them
                r = max(cv.d(8), (sm.width(m["tag"], size, True) / PT + 0.03) / 1.414, size * 1.3 / PT / 1.414)
                out.append(shape_el("ellipse", cv.x(at_x) - r, cv.y(at_y) - r, 2 * r, 2 * r,
                                    f"dg:number m{entry[1] + 1}", fill=c["paper"], line=c["ink"], line_w=0.75,
                                    paras=[para([{"text": m["tag"], "size": size, "color": c["ink"], "bold": True,
                                                  "italic": False, "mono": False}], "center")], inset=0,
                                    role="diagram"))
        elif entry[0] == "note":
            _, x, top, w, h, rows = entry
            paras = [para([{"text": r, "size": cv.pt(12), "color": c["soft"], "bold": False, "italic": False,
                            "mono": False}], "center", line_spacing=1.15) for r in rows]
            out.append(shape_el("foldedCorner", cv.x(x), cv.y(top), cv.d(w), cv.d(h), f"dg:note {j + 1}", fill=c["paper2"],
                                line=c["rule2"], line_w=0.75, paras=paras, inset=0.04, role="diagram"))
        elif entry[0] == "divider":
            _, at, text = entry
            out.append({"kind": "line", "x": cv.x(lay["left"] + 12), "y": cv.y(at), "w": cv.d(lay["right"] - lay["left"] - 24),
                        "h": 0, "x1": cv.x(lay["left"] + 12), "y1": cv.y(at), "x2": cv.x(lay["right"] - 12), "y2": cv.y(at),
                        "color": c["rule2"], "width": 0.75, "dash": "dash", "head": False, "tail": False,
                        "name": f"dg:divider {j + 1}", "role": "diagram"})
            if text:
                size = max(T.SIZE["caption"], cv.pt(11))
                out.append(text_el(cv.x(lay["left"] + 16), cv.y(at) + 0.04, 3.5, size * 1.3 / PT + 0.04,
                                   [para([{"text": f"[{text}]", "size": size, "color": c["soft"], "bold": False,
                                           "italic": False, "mono": False}])], f"dg:divider label {j + 1}",
                                   role="diagram", inset=0.02))
    return out


def _primitive_els(scene, cv: _Canvas, ctx: dict) -> list[dict]:
    """A scene without a model (timeline): its rects, circles, lines and words as shapes."""
    out = []
    c = ctx["colours"]
    for i, item in enumerate(scene.items):
        kind = item[0]
        if kind == "rect":
            _, x, y, w, h, rx, look = item
            out.append(shape_el("roundRect" if rx else "rect", cv.x(x), cv.y(y), cv.d(w), cv.d(h), f"dg:rect {i}",
                                fill=_look_colour(ctx, look, "fill"), line=_look_colour(ctx, look, "stroke"),
                                radius=cv.d(rx) if rx else None, role="diagram"))
        elif kind == "circle":
            _, cx, cy, r, look = item
            out.append(shape_el("ellipse", cv.x(cx - r), cv.y(cy - r), cv.d(2 * r), cv.d(2 * r), f"dg:dot {i}",
                                fill=_look_colour(ctx, look, "fill"), line=_look_colour(ctx, look, "stroke"), role="diagram"))
        elif kind == "line":
            _, x1, y1, x2, y2, look = item
            out.append({"kind": "line", "x": min(cv.x(x1), cv.x(x2)), "y": min(cv.y(y1), cv.y(y2)),
                        "w": abs(cv.x(x2) - cv.x(x1)), "h": abs(cv.y(y2) - cv.y(y1)), "x1": cv.x(x1), "y1": cv.y(y1),
                        "x2": cv.x(x2), "y2": cv.y(y2), "color": _look_colour(ctx, look, "stroke") or c["rule2"],
                        "width": 0.75, "dash": _dash_of(look), "head": False, "tail": False, "name": f"dg:line {i}",
                        "role": "diagram"})
        elif kind == "text":
            _, x, y, words, look, anchor = item
            size = cv.pt(diagram_svg.LOOKS[look]["size"])
            w = sm.width(words, size) / PT + 0.08
            left = cv.x(x) - (w / 2 if anchor == "middle" else w if anchor == "end" else 0)
            colour = ctx["colours"].get(diagram_svg.LOOKS[look].get("fill", "ink"), c["ink"])
            out.append(text_el(left, cv.y(y) - size / PT, w, size * 1.3 / PT, [para([{
                "text": words, "size": size, "color": colour, "bold": diagram_svg.LOOKS[look].get("weight", 400) >= 600,
                "italic": False, "mono": False}], {"middle": "center", "end": "right"}.get(anchor, "left"))],
                f"dg:text {i}", role="diagram", inset=0.02))
    return out or [_message_box(cv.x0, cv.y0, 4, 1, "그림을 그리지 못했습니다.", ctx)]


def _diagram(slide: dict, model: dict, ctx: dict):
    p = ctx["p"]
    block = model["blocks"][0]
    try:
        scene = slides.diagram_scene(block)
    except diagram_svg.DiagramError as exc:
        _title(slide, model, ctx)
        slide["elements"].append(_message_box(T.MARGIN + 2, 2.6, T.CONTENT_W - 4, 1.4,
                                              f"다이어그램을 그리지 못했습니다: {diagram_svg.why(exc)}", ctx))
        return
    if scene.title and not block.get("piece") and not model.get("titled"):
        model = {**model, "title": scene.title}
        slide["title"] = scene.title
    _title(slide, model, ctx)
    cx, cy, cw, ch = T.CANVAS
    lead = _lead(slide, model, ctx, cy + 0.08)
    cy, ch = cy + lead, ch - lead
    caption = block.get("caption") or ""
    if caption:
        ch -= 0.38
    slide["elements"].append(diagram_elements(scene, (cx, cy, cw, ch), ctx, block.get("alt") or scene.desc))
    if caption:
        slide["elements"].append(text_el(cx, cy + ch + 0.04, cw, 0.34, [para(runs(caption, T.SIZE["caption"], p["soft"], ctx,
                                                                                 markdown=False))],
                                         "caption:diagram", role="caption", anchor="middle"))


BUILDERS = {"title": _cover, "section": _section, "summary": _content, "content": _content,
            "two_column": _content, "appendix": _content, "table": _table, "chart": _chart, "diagram": _diagram,
            "kpi": _kpi, "quote": _quote, "image": _image}


def walk(elements):
    """Every element, groups' children after their group."""
    for el in elements:
        yield el
        if el["kind"] == "group":
            yield from walk(el["children"])
