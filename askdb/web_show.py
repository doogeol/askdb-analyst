"""Web server: the `show` hooks (design 0.7b §1.2, §1.3). `ctx` is built by `web.create_app`."""
from __future__ import annotations

import os
import traceback

from . import show, sources
from .web_material import ATTACHMENTS

MAX_SOURCES = 10  # git sources named in the note


def noted() -> bool:
    return os.environ.get("ASKDB_SHOW_NOTE", "1").strip() != "0"


def facts(project, asked: set[str], attached: list) -> list[str]:
    """What the server has at hand, without running git."""
    lines = []
    if "diff" in asked:
        names = [s["name"] for s in project.load()["sources"] if sources.git_root(project, s) is not None]
        if names:
            lines.append(f"Git 자료: {', '.join(names[:MAX_SOURCES])}")
    if attached:
        lines.append(f"첨부한 파일: {', '.join(f'{ATTACHMENTS}/{path}' for path in attached)}")
    return lines


def routes(ctx) -> list:
    def note(project, hub, node, data):
        """Extra hook: the sentence that teaches `show`, only for a question that asks to see."""
        question = data.get("question")
        asked = show.wanted(question) if isinstance(question, str) and noted() else set()
        if not asked:
            return [], None, {}
        attached = [p for p in data.get("attachments") or [] if isinstance(p, str)]
        return ["\n".join([show.SHOW_NOTE, *facts(project, asked, attached)])], None, {}

    def shows(project, hub, ask, found) -> dict:
        """Answer hook: `entry.shows`, or nothing. A failure here never costs the answer."""
        try:
            groups = show.resolve(project, hub, found.text, ask.question, ask.attachments)
        except Exception:
            traceback.print_exc()
            return {}
        return {"shows": groups} if groups else {}

    ctx.extra_hooks.append(note)
    ctx.answer_hooks.append(shows)
    return []
