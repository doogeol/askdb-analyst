"""The version of each file reader, kept with what it read (reuse.py) and with what it could not
read (isolate.Memory).

A file is read again only when it changed, when the version of its own reader changed, or when the
person asks for it (다시 시도). Raising one number below therefore re-reads only the files of that
kind; raising CORE re-reads everything.

**Raise the number of a kind whenever its reader may now make something else of the same bytes**:
other text, tables, chunks, notes or pictures. CORE covers what every reader shares: chunking,
redaction, the stored document and the shape of a reuse entry (reuse.py). A library that reads a
kind is part of that kind's version by itself (`LIBRARIES`).
"""
from __future__ import annotations

import hashlib
import sys
from functools import lru_cache

CORE = 2  # 0.8.7: pictures and tables inside PDF, Office, HTML and mail are kept, and replayed by a reuse entry
# Re-read multi-image formats once to repair older ledgers that kept only the first occurrence.
VERSIONS = {
    "text": 1,      # code, notes, settings (ingest.Loader.text)
    "html": 2,      # local web pages (ingest.Loader.converted_page / web_page)
    "csv": 1,
    "json": 1,
    "parquet": 1,
    "sqlite": 1,
    "xlsx": 3,      # streaming worksheets, including merged cells
    "office": 2,    # .docx .pptx (extract.office_text, imgtools.office_pictures)
    "pdf": 2,       # extract.py, specstore.py / specparse*.py, imgtools.pdf_bitmaps
    "hwp": 2,       # .hwp .hwpx
    "mail": 2,      # .eml .msg (mail.py)
    "picture": 1,   # imgstore.py listing (the words in a picture are kept by imgstore by content)
    "odf": 2,
    "other": 1,     # listed by name only: archives, unknown kinds, files over a size limit
}
LIBRARIES = {
    "csv": ("duckdb",), "json": ("duckdb",), "parquet": ("duckdb",), "sqlite": ("duckdb",),
    "xlsx": ("duckdb", "openpyxl"), "pdf": ("pypdf", "cryptography"), "hwp": ("olefile",),
    "mail": ("olefile",), "office": ("olefile",),
}


def kind(name: str) -> str:
    """The reader of a file by its name (a relative path or a bare name)."""
    from . import extract, ingest, mail

    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    ext = ("." + base.rsplit(".", 1)[1].lower()) if "." in base.lstrip(".") else ""
    if ext in ingest.HTML_EXT:
        return "html"
    if ext in ingest.CSV_EXT:
        return "csv"
    if ext in ingest.JSON_EXT:
        return "json"
    if ext == ".parquet":
        return "parquet"
    if ext in ingest.SQLITE_EXT:
        return "sqlite"
    if ext == ".xlsx":
        return "xlsx"
    if ext in ingest.OFFICE_EXT:
        return "office"
    if ext == ".pdf":
        return "pdf"
    if ext in extract.FORMATS:
        return "hwp"
    if ext in mail.FORMATS:
        return "mail"
    if ext in ingest.MEDIA_EXT | ingest.PICTURE_EXT:
        return "picture"
    if ext in ingest.ODF_EXT:
        return "odf"
    if ext in ingest.TEXT_EXT or not ext or base in {"Dockerfile", "Makefile"}:
        return "text"
    return "other"


@lru_cache(maxsize=None)
def _library(name: str) -> str:
    try:
        return str(getattr(__import__(name), "__version__", ""))
    except ImportError:
        return "-"  # present or not decides too


@lru_cache(maxsize=None)
def _core() -> str:
    from . import ingest, reuse

    return hashlib.sha256("\0".join(
        [str(CORE), f"{sys.version_info[0]}.{sys.version_info[1]}", reuse.DOCUMENT_COLUMNS,
         ingest.MEDIA_TABLE]).encode()).hexdigest()[:16]


def version(name: str) -> str:
    """What the reader of this file is: its kind, its number, its libraries and CORE."""
    found = kind(name)
    libraries = ",".join(f"{lib}={_library(lib)}" for lib in LIBRARIES.get(found, ()))
    return f"{found}:{VERSIONS[found]}:{libraries}:{_core()}"
