"""MDX notes: the server's glue (docs/design-mdx.md §5). A page whose file ends in `.mdx` is read, never run:
the words of a note come from `mdx.lower`, the positions from `mdx.mask`. This module changes a page's type
(the only thing that does: a save, a rename and a move keep the extension)."""
from __future__ import annotations

import datetime as dt

from . import wiki, wiki_fs, wiki_history

TYPES = ("md", "mdx")


def body_of(page: wiki.Page, to: str) -> tuple[str, list, int]:
    """(the body the page would hold as `to`, the notes for the dialog, how many escapes were added)."""
    from . import mdx
    held = wiki.held_body(page)
    if to == "mdx":
        text, count = mdx.escape_for_mdx(held)
        tree = mdx.parse(text)   # a line that would now be an import/export has no escape in Markdown
        notes = [{"code": "esm", "line": node["line"]} for node in tree.get("children", [])
                 if node.get("type") == "esm"]
        return text, notes, count
    done = mdx.lower(mdx.parse(held))
    return done["markdown"], done["notes"], 0


def convert(project, path: str, to: str, sha=None, links: bool = True, dry: bool = False) -> dict:
    """`path` becomes an `.md` or an `.mdx` page. `dry` writes nothing and returns the new body as `text`."""
    if to not in TYPES:
        raise wiki.WikiError("to 는 md, mdx 중 하나입니다.")
    with wiki.lock(project):
        file = wiki_fs.locate(project, path, "page")
        rel = wiki.nfc(path)
        page = wiki.read_page(rel, file)
        if page.kind == "index":
            raise wiki_fs.error(400, "system", wiki_fs.TEXT["index"])
        if page.meta.get("built_from"):
            raise wiki_fs.error(400, "system", wiki_fs.TEXT["built_move"])
        wiki_fs.checked(page, sha)
        if page.big:
            raise wiki.WikiError("문서가 너무 커서 여기서는 바꿀 수 없습니다. 편집기에서 고치세요.")
        if wiki.page_type(rel) == to:
            raise wiki_fs.error(400, "same", wiki_fs.TEXT["same"])
        folder, _ = wiki_fs.parts(rel)
        if to == "mdx" and (not folder or folder.split("/")[0] in wiki.KINDS):
            raise wiki_fs.error(400, "reserved", wiki_fs.TEXT["mdx_reserved"])
        name = f"{wiki.stem(file.name)}.{to}"
        wiki_fs.free(file.parent, wiki.nfc(name).casefold(), file)   # `x.md` and `x.mdx` are one name (D2)
        new_rel = f"{folder}/{wiki.nfc(name)}" if folder else wiki.nfc(name)
        wiki_fs.fits(project, new_rel)
        text, notes, escaped = body_of(page, to)
        wiki.check_size(text)
        done = {"path": new_rel, "notes": notes, "escaped": escaped}
        if dry:
            relinked = wiki_fs.relink(project, {rel: new_rel}, {}, links, True)
            return {**done, "links": relinked, **relinked, "text": text}
        meta = dict(page.meta) or {"title": page.title}
        meta["updated"] = dt.date.today().isoformat()
        written = wiki.rewrite(page, meta, body=text)
        wiki_history.keep(project, page, "convert")
        with wiki_fs.writing():
            wiki.write_file(file, written)
        wiki_fs.put(file, file.with_name(name))
        relinked = wiki_fs.relink(project, {rel: new_rel}, {}, links, False)   # after the move, before pins and drafts
        wiki_fs.drop_drafts(project, rel, moved_to=new_rel)
        wiki_fs.follow(project, rel, new_rel, folder=False)
        return {**done, "links": relinked, **relinked}
