"""Report visuals based on the same measurements and chart styling as the slide export."""
from __future__ import annotations

from . import visual_required


def read(block):
    if block.kind == "code" and block.data[0] in ("chart", "kpi"):
        return visual_required.parse_fence(*block.data)
    return None


def metric_text(value):
    """Keep every significant digit from the recorded KPI, including fractions of a unit."""
    return f"{value:,}" if isinstance(value, (float, int)) else str(value)


def chart_table(spec):
    """A literal, lossless fallback when a native Office chart cannot be built."""
    series = spec["series"]
    head = [spec.get("xname") or "항목", *(s.get("name") or f"계열 {i}" for i, s in enumerate(series, 1))]
    rows = [[str(label)] + ["" if s["values"][i] is None else str(s["values"][i]) for s in series]
            for i, label in enumerate(spec.get("xv", spec["x"]))]
    return {"head": head, "rows": rows, "align": ["left"] + ["right"] * len(series)}


def office_chart(spec, width, height):
    """Reuse the slide writer's Office drawing and protected workbook. No presentation is saved."""
    from pptx import Presentation

    from . import pptx_deck, slide_plan, slide_theme

    model = slide_plan.chart_model(spec, {"template": "light", "p": slide_theme.palette()})
    # Slides can shorten labels or combine small slices. Keep the report's measurements intact.
    model["categories"] = [str(v) for v in spec["x"]]
    for series, raw in zip(model["series"], spec["series"]):
        series["name"] = raw.get("name") or series["name"]
        series["values"] = raw["values"]
    if model["type"] == "donut" and len(model["point_colors"]) != len(spec["x"]):
        colors = slide_theme.series("light")
        model["point_colors"] = [colors[i % len(colors)] for i in range(len(spec["x"]))]
    prs = Presentation()
    shapes = prs.slides.add_slide(prs.slide_layouts[6]).shapes
    pptx_deck._chart(shapes, {"x": 0, "y": 0, "w": width / 1440, "h": height / 1440, "chart": model}, False)
    part = shapes[-1].chart.part
    return part.blob, part.chart_workbook.xlsx_part.blob, part._element.xlsx_part_rId
