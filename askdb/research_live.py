"""딥리서치 and the live web: the budget of one research, and the second look at a quoted page.

Nothing here widens what may be read. The sites are those the person already turned live and agreed
to (`live.sources_of`); a sub-question reads them through the quick answer's own tool, and the
second look goes through the same `live.Reader`, so address checks, robots.txt and proxy rules stay
the crawl's own. What this module adds is a ceiling over the whole research (pages, requests),
separate from a quick answer's, and short snippets around the quoted words so that the citation
check has something to compare with.
"""
from __future__ import annotations

import asyncio

from . import live
from .config import Project

PAGES, REQUESTS = None, None  # the research-wide ceilings (설정: web_pages, web_requests): none by default (0.8.10)
UNBOUNDED = 10 ** 9  # what "none" counts as where a number is needed (a sub-question's share)
AROUND = 120  # characters kept on each side of a quote found on a page: a snippet, never the page


def allowed(project: Project, only: list[str] | None = None) -> list[str]:
    """The live sites a research may read: those of the quick answer, within the chat's scope."""
    return live.allowed(project, only)


def free(web: dict, held: list[int] | None = None) -> tuple[int, int]:
    """(pages, requests) nobody has read or holds. `held` is what running sub-questions have reserved."""
    pages, requests = held or (0, 0)
    most_pages, most_requests = (UNBOUNDED if v is None else v for v in (web.get("max_pages"), web.get("max_requests")))
    return (max(most_pages - web.get("pages", 0) - pages, 0),
            max(most_requests - web.get("requests", 0) - requests, 0))


def left(web: dict, held: list[int] | None = None) -> bool:
    """Whether the research may still read pages."""
    return all(free(web, held))


def charge(web: dict, events: list[dict], requests: int | None = None) -> None:
    """Count what a sub-question read: a page per page that was read, a request per attempt."""
    # finding in the stored copy asks no site; a sitemap is a request but not a page
    asked = [e for e in events if e.get("kind") != "find"]
    web["pages"] = web.get("pages", 0) + sum(1 for e in asked if e.get("state") == "ok" and e.get("kind") != "sitemap")
    web["requests"] = web.get("requests", 0) + (len(asked) if requests is None else requests)


def snippet_around(text: str, quote: str) -> str | None:
    """The quote with a little of its surroundings, when the page has it (spaces and case ignored)."""
    squashed = " ".join(str(text).split())
    at = squashed.lower().find(" ".join(str(quote).split()).lower())
    if at < 0 or not quote.strip():
        return None
    return squashed[max(0, at - AROUND):at + len(quote) + AROUND]


def page_text(result: dict) -> str:
    tables = "\n".join(str(t) for t in result.get("tables") or [])
    return f"{result.get('title') or ''}\n{result.get('text') or ''}\n{tables}"


async def look_again(project: Project, names: list[str], wanted: list[tuple[str, str]], web: dict,
                     reader=None, held: list[int] | None = None) -> dict[str, str]:
    """{url: snippet} for the (url, quote) pairs whose page still says the quote. Each page is read at
    most once and is charged to `web`; nothing is read once the ceiling is reached. `reader` is a
    `live.Reader`-like object (tests give a fake one)."""
    if not wanted or not names:
        return {}
    reader = reader or live.Reader(project, names)
    found: dict[str, str] = {}
    pages: dict[str, str | None] = {}
    for url, quote in wanted:
        if url not in pages:
            if not left(web, held):
                break
            charge(web, [{"state": "ok"}])  # taken before the read: others look at the same counters
            try:
                result = await asyncio.to_thread(reader.read, url, 0)
                pages[url] = page_text(result)
            except Exception:  # refused, failed, or out of the reader's own budget: no second look
                pages[url] = None
                web["pages"] -= 1
        if pages[url] and url not in found:
            snippet = snippet_around(pages[url], quote)
            if snippet:
                found[url] = snippet
    return found
