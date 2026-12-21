"""Web server: the media route (design 0.7b §2.2). `ctx` is built by `web.create_app`.

Photos and videos are the one kind of original askdb sends to the browser. Only a file that the
sync listed in `docs.media` can be asked for, and the path joined to the disk is the table's
string, never the request's. Written by hand: the type comes from a fixed table and a `Range`
request is answered the same way in every build.
"""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from urllib.parse import quote

from starlette.background import BackgroundTask
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from . import diffs, files, gitwiki, osdep, sources, uploads
from .config import Project
from .db import QueryError
from .ingest import MEDIA_EXT, lit

MISSING = "이 파일은 지금 자료에 없습니다"
TOO_BIG = "너무 커서 여기서 보여 줄 수 없습니다"
BAD_FILE = "사진이나 동영상이 아닌 파일이어서 보여 줄 수 없습니다"
MAX_IMAGE, MAX_VIDEO = 30_000_000, 2_000_000_000
BLOCK = 256 * 1024
TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
         ".webp": "image/webp", ".bmp": "image/bmp", ".mp4": "video/mp4", ".m4v": "video/mp4",
         ".webm": "video/webm"}
RANGE = re.compile(r"bytes=(\d*)-(\d*)")


def span(header: str | None, size: int) -> tuple[int, int] | str | None:
    """The (first, last) byte of one satisfiable range; "unsatisfiable" for one that lies past the
    end; None (answer with the whole file) for no header, several ranges or a malformed one."""
    found = RANGE.fullmatch((header or "").strip())
    if not found or found.group(1) == found.group(2) == "":
        return None
    first, last = found.groups()
    if not first:  # the last n bytes
        n = int(last)
        return "unsatisfiable" if n == 0 else (max(0, size - n), size - 1)
    start = int(first)
    if last and int(last) < start:
        return None
    return "unsatisfiable" if start >= size else (start, min(int(last), size - 1) if last else size - 1)


def pieces(handle, start: int, count: int):
    """`count` bytes from `start`, in blocks; the file is closed when the body ends or is dropped."""
    try:
        handle.seek(start)
        while count > 0:
            block = handle.read(min(BLOCK, count))
            if not block:
                break
            count -= len(block)
            yield block
    finally:
        handle.close()


def routes(ctx) -> list:
    def refuse(status: int, message: str, code: str):
        return ctx.ApiError(status, message, code)

    def listed(project: Project, source: str, path: str) -> tuple[dict, str]:
        """(source entry, the path of the `docs.media` row), or 404 without touching the disk."""
        if not (source and path and files.usable(source) and files.usable(path)):
            raise refuse(404, MISSING, "not_found")
        entry = next((s for s in project.load()["sources"] if s["name"] == source), None)
        if entry is None or entry.get("type") == "site" or not project.warehouse.is_file():
            raise refuse(404, MISSING, "not_found")
        try:
            found = files.rows(project, f"SELECT path FROM docs.media WHERE source = {lit(source)} "
                                        f"AND path = {lit(path)} LIMIT 1", 1)
        except QueryError:  # a warehouse built before there was `docs.media`
            found = []
        if not found:
            raise refuse(404, MISSING, "not_found")
        return entry, found[0][0]

    def target(project: Project, entry: dict, path: str) -> tuple[Path, str]:
        """The file on disk and its extension; every doubt is a 404."""
        ext = Path(path).suffix.lower()
        segments = path.split("/")
        if ext not in MEDIA_EXT or any(s in ("", ".", "..") or "\\" in s or ":" in s for s in segments):
            raise refuse(404, MISSING, "not_found")
        own = None  # as in ingest: our own outputs are never shown
        root = sources.local_root(project, entry)
        inside = gitwiki.split(project, entry, path)  # a page or picture of the repository's wiki
        if inside is not None:
            root, segments = inside[0], inside[1].split("/")
        if root is None:
            raise refuse(404, MISSING, "not_found")
        if entry.get("type") == "folder" and project.root.is_relative_to(root.resolve()):
            own = project.root.relative_to(root.resolve()).as_posix()
        if diffs.hidden(path, entry, own) is not None:  # the rules may have changed since the sync
            raise refuse(404, MISSING, "not_found")
        here = root
        for segment in segments:
            here = here / segment
            if os.path.lexists(here) and osdep.is_link(here):
                raise refuse(404, MISSING, "not_found")
        try:
            if not here.resolve().is_relative_to(root.resolve()) or not here.is_file():
                raise refuse(404, MISSING, "not_found")
        except OSError:
            raise refuse(404, MISSING, "not_found") from None
        return here, ext

    def opened(project: Project, source: str, path: str):
        """(open file, size, extension, file name) of a listed photo or video, or an ApiError."""
        entry, path = listed(project, source, path)
        here, ext = target(project, entry, path)
        try:
            handle = open(here, "rb")
        except OSError:
            raise refuse(404, MISSING, "not_found") from None
        try:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise refuse(404, MISSING, "not_found")
            if info.st_size > (MAX_VIDEO if TYPES[ext].startswith("video/") else MAX_IMAGE):
                raise refuse(413, TOO_BIG, "too_large")
            if not uploads.media_matches(ext, handle.read(16)):
                raise refuse(415, BAD_FILE, "bad_type")
            return handle, info.st_size, ext, path.rsplit("/", 1)[-1]
        except BaseException:
            handle.close()
            raise

    @ctx.api
    async def media(request):
        _, project, _ = ctx.open_project(request)
        params = request.query_params
        handle, size, ext, name = await ctx.blocking(opened, project, params.get("source", ""),
                                                      params.get("path", ""))
        headers = {"Content-Type": TYPES[ext], "Accept-Ranges": "bytes",
                   "Content-Disposition": f"inline; filename*=UTF-8''{quote(name, safe='')}"}
        wanted = span(request.headers.get("range"), size)
        if wanted == "unsatisfiable":
            handle.close()
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}",
                                                      "Content-Length": "0"})
        status, start, count = 200, 0, size
        if wanted:
            status, start, count = 206, wanted[0], wanted[1] - wanted[0] + 1
            headers["Content-Range"] = f"bytes {wanted[0]}-{wanted[1]}/{size}"
        headers["Content-Length"] = str(count)
        if request.method == "HEAD":
            handle.close()
            return Response(status_code=status, headers=headers)
        return StreamingResponse(pieces(handle, start, count), status_code=status, headers=headers,
                                 background=BackgroundTask(handle.close))  # also when never started

    return [Route(ctx.base + "/media", media, methods=["GET", "HEAD"])]
