"""The keyword note of one question (중요 키워드 색): the browser says in the ask body how marks are drawn.

`"keywords": "off" | "model" | "auto"` (missing or anything else: "auto"). With "off" the model gets no
note and draws no marks; otherwise `keywords.guidance` goes after the snippet block as one more note
(`agent.Extra.notes`), so the prompt goldens of a question without it are unchanged.
"""
from __future__ import annotations

from . import keywords


def mode_of(data) -> str:
    """The `keywords` field of an ask body, strictly: one of keywords.MODES, else "auto"."""
    given = data.get("keywords") if isinstance(data, dict) else None
    return given if isinstance(given, str) and given in keywords.MODES else "auto"


def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the guidance note unless the request turned keyword colours off."""
    note = keywords.guidance({"mode": mode_of(data)})
    return ([note] if note else []), None, {}
