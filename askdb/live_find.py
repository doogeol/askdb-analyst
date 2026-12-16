"""Finding the right page of a big site (docs/design-live-web.md §14): the pieces that need no network.

- `passages`: the parts of one page that matter for a query (BM25 inside the page, and 의미 검색 when the
  model is there), so that a page costs the model a few thousand characters instead of all of it.
- `search_query`: the words a model may send to a site's own search. Only short plain text: anything that
  looks like encoded data is refused, because the query leaves this computer in the address.
- `SitemapParser`: a sitemap read while it streams, in linear time, with caps.
- `collected`: the pages of a website source that the last sync stored, searched with the warehouse's
  BM25 and the vectors of 의미 검색. It costs no request to the site.
"""
from __future__ import annotations

import csv
import datetime as dt
import html
import math
import re
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit

PASSAGES, PASSAGE_CHARS = 5, 1500
MEANING_RERANK = 12  # passages of one page that 의미 검색 reorders (the model's time is the cost)
MAX_QUERY, MAX_WORDS, MAX_WORD = 80, 8, 30
STALE_DAYS = 7

_WORDS = re.compile(r"[a-z0-9]+")
_HANGUL = re.compile(r"[가-힣]+")


def tokens(text: str) -> list[str]:
    """The tokens of `docs.tokenize`: Latin and digit words, and Korean as two-letter pieces."""
    low = text.lower()
    out = _WORDS.findall(low)
    for word in _HANGUL.findall(text):
        out.extend([word] if len(word) < 2 else [word[i:i + 2] for i in range(len(word) - 1)])
    return out


# --- passages of one page --------------------------------------------------------------------------

def split(text: str, size: int = PASSAGE_CHARS) -> list[dict]:
    """[{"start", "heading", "text"}]: lines grouped up to `size` characters; a heading starts a passage."""
    found: list[dict] = []
    heading, lines, start, at, length = "", [], 0, 0, 0

    def close() -> None:
        nonlocal lines, length
        if lines:
            found.append({"start": start, "heading": heading, "text": "\n".join(lines)})
        lines, length = [], 0

    for line in text.split("\n"):
        here = at
        at += len(line) + 1
        if line.startswith("#"):
            close()
            heading, start = line.lstrip("#").strip()[:120], here
        while len(line) > size:  # one very long line: cut at a space where there is one
            cut = line.rfind(" ", size // 2, size)
            cut = cut if cut > 0 else size
            if length:
                close()
            start = here
            found.append({"start": here, "heading": heading, "text": line[:cut]})
            here += cut
            line = line[cut:].lstrip()
        if length and length + len(line) + 1 > size:
            close()
        if not lines:
            start = here
        lines.append(line)
        length += len(line) + 1
    close()
    return found


def bm25(query: list[str], docs: list[list[str]], k1: float = 1.2, b: float = 0.75) -> list[float]:
    if not query or not docs:
        return [0.0] * len(docs)
    n = len(docs)
    df = Counter(term for doc in docs for term in set(doc))
    avg = sum(len(doc) for doc in docs) / n or 1
    wanted = set(query)
    scores = []
    for doc in docs:
        counts = Counter(t for t in doc if t in wanted)
        score = 0.0
        for term, tf in counts.items():
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(doc) / avg))
        scores.append(score)
    return scores


def _meaning(query: str, texts: list[str]) -> list[float] | None:
    """Closeness in meaning of each text to the query, or None (setting off, no model, any failure)."""
    try:
        from . import vectors

        if not vectors.enabled() or vectors.model_dir() is None:
            return None
        asked = vectors.question_vector(query[:2000])
        if asked is None:
            return None
        wanted, embedder = asked
        found = (vectors.FakeEmbedder().embed(texts, "passage") if vectors.model_dir() == "fake"
                 else vectors.service().embed(texts, "passage"))
        return [float(row @ wanted) for row in found]
    except Exception:  # a page is still read by words alone
        return None


def passages(text: str, query: str, n: int = PASSAGES, size: int = PASSAGE_CHARS) -> tuple[list[dict], str]:
    """(the `n` passages that matter most for `query`, best first, and how they were ranked). Without a
    query the page's beginning. Each passage: {"start", "heading", "text"}."""
    parts = split(text, size)
    asked = tokens(query)
    if not parts or not asked:
        return parts[:n], "앞부분"
    scores = bm25(asked, [tokens(p["heading"] + " " + p["text"]) for p in parts])
    order = sorted(range(len(parts)), key=lambda i: (-scores[i], i))
    how = "단어"
    near = _meaning(query, [parts[i]["heading"] + "\n" + parts[i]["text"] for i in order[:MEANING_RERANK]])
    if near is not None:  # reciprocal-rank fusion of the two orders, over the passages words chose
        by_meaning = sorted(range(len(near)), key=lambda j: -near[j])
        fused = Counter({order[j]: 0.0 for j in range(len(near))})
        for rank, j in enumerate(range(len(near))):
            if scores[order[j]] > 0:  # a passage no word of the query is in has no rank by words
                fused[order[j]] += 1 / (60 + rank)
        for rank, j in enumerate(by_meaning):
            fused[order[j]] += 1 / (60 + rank)
        head = sorted(fused, key=lambda i: (-fused[i], i))
        order = head + order[len(head):]
        how = "단어+의미"
    if scores[order[0]] <= 0 and near is None:
        return parts[:n], "앞부분 (맞는 단어 없음)"
    return [parts[i] for i in order[:n]], how


def relevant_tables(tables: list, query: str, n: int = 3) -> list:
    asked = set(tokens(query))
    if not asked:
        return tables[:2]
    scored = []
    for i, table in enumerate(tables):
        words = set(tokens(" ".join(" ".join(map(str, row)) for row in table[:200])))
        hit = len(asked & words)
        if hit:
            scored.append((-hit, i))
    return [tables[i] for _, i in sorted(scored)[:n]]


def rank_links(links: list[str], anchors: list[str], query: str) -> list[int]:
    """Positions of the links, the ones whose words or address fit the query first, then page order."""
    asked = set(tokens(query))
    if not asked:
        return list(range(len(links)))
    def score(i: int) -> int:
        words = set(tokens((anchors[i] if i < len(anchors) else "") + " " + unquote(urlsplit(links[i]).path)))
        return len(asked & words)
    return sorted(range(len(links)), key=lambda i: (-score(i), i))


# --- the words sent to a site's search -------------------------------------------------------------

_ALLOWED = re.compile(r"[\w가-힣ㄱ-ㅎㅏ-ㅣ .,·'\"()+#-]+")


MAX_DIGITS = 9
VALUE_CHARS = 80  # a longer cell is prose (a document's text), not a value of the data
MAX_VALUE_WORDS = 200_000


def words_of(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]+", text.lower()) if len(w) >= 2}


def from_the_data(query: str, values: set[str]) -> bool:
    """Whether most words of a search query are words of this question's SQL result values."""
    asked = words_of(query)
    return bool(asked) and len(asked & values) * 2 > len(asked)


def search_query(text) -> str:
    """The query as sent, or ValueError with the Korean reason. Plain words only (design §14.3)."""
    if not isinstance(text, str):
        raise ValueError("검색어는 글자여야 합니다")
    query = " ".join(text.split())
    if not query:
        raise ValueError("검색어가 비어 있습니다")
    if len(query) > MAX_QUERY:
        raise ValueError(f"검색어는 {MAX_QUERY}자까지입니다")
    if not _ALLOWED.fullmatch(query) or "_" in query:
        raise ValueError("검색어에는 글자·숫자·띄어쓰기와 . , · ' \" ( ) + # - 만 쓸 수 있습니다")
    words = query.split(" ")
    if len(words) > MAX_WORDS:
        raise ValueError(f"검색어는 {MAX_WORDS}단어까지입니다")
    if sum(c.isdigit() for c in query) >= MAX_DIGITS:  # counted across "-", ".", spaces: an ID in pieces
        raise ValueError(f"숫자가 모두 합쳐 {MAX_DIGITS}자리 이상인 검색어는 보내지 않습니다")
    for word in words:
        bare = word.strip(".,·'\"()+#-")
        if len(word) > MAX_WORD:
            raise ValueError(f"한 단어는 {MAX_WORD}자까지입니다")
        if re.search(r"[0-9a-fA-F]{12,}", bare) or re.search(r"\d{10,}", bare):
            raise ValueError("숫자·16진 문자열처럼 보이는 검색어는 보내지 않습니다")
        letters = re.sub(r"[^A-Za-z0-9]", "", bare)
        if len(letters) >= 10 and re.search(r"\d", letters) and re.search(r"[A-Za-z]", letters):
            changes = sum(1 for a, b in zip(letters, letters[1:]) if a.isdigit() != b.isdigit()
                          or (a.isalpha() and b.isalpha() and a.islower() != b.islower()))
            if changes >= 3:
                raise ValueError("부호화한 자료처럼 보이는 검색어는 보내지 않습니다")
        if re.fullmatch(r"[A-Za-z0-9+/=]{16,}", bare) or len(letters) >= 24:
            raise ValueError("부호화한 자료처럼 보이는 검색어는 보내지 않습니다")
    counts = Counter(w.lower() for w in words)
    if counts and max(counts.values()) >= 3:
        raise ValueError("같은 단어를 되풀이한 검색어는 보내지 않습니다")
    short = [w for w in words if re.fullmatch(r"[A-Za-z0-9]{1,3}", w)]
    if len(short) >= 5:
        raise ValueError("짧은 조각을 늘어놓은 검색어는 보내지 않습니다")
    from .ingest import redact

    if redact(query)[0] != query:
        raise ValueError("비밀값으로 보이는 검색어는 보내지 않습니다")
    return query


# --- sitemaps ----------------------------------------------------------------------------------

class SitemapParser:
    """Feed it text as it arrives. It keeps <url> entries (loc, lastmod) and the <loc> of <sitemap>
    entries; a text sitemap is one address a line. Linear: every tag is looked at once, and a piece
    without its closing `>` is kept only up to MAX_HELD characters."""

    MAX_HELD = 4096

    def __init__(self, max_urls: int):
        self.urls: list[tuple[str, str]] = []
        self.children: list[str] = []
        self.max_urls = max_urls
        self.full = False
        self.cut = False  # the reader stopped at a cap
        self.held = ""
        self.kind: str | None = None  # "xml" or "text", decided by the first characters
        self.entry: str | None = None  # "url" or "sitemap"
        self.field: str | None = None  # "loc" or "lastmod"
        self.value: list[str] = []
        self.loc = self.lastmod = ""

    def feed(self, text: str) -> None:
        if self.full:
            return
        text = self.held + text
        self.held = ""
        if self.kind is None:
            start = text.lstrip("﻿ \r\n\t")[:1]
            if not start:
                self.held = text[-self.MAX_HELD:]
                return
            self.kind = "xml" if start == "<" else "text"
        if self.kind == "text":
            lines = text.split("\n")
            self.held = lines.pop()[-self.MAX_HELD:]
            for line in lines:
                line = line.strip()
                if line.startswith(("http://", "https://")):
                    self._url(line, "")
            return
        at = 0
        while not self.full:
            open_ = text.find("<", at)
            if open_ < 0:
                self._text(text[at:])
                return
            self._text(text[at:open_])
            close = text.find(">", open_)
            if close < 0:
                self.held = text[open_:open_ + self.MAX_HELD]
                return
            self._tag(text[open_ + 1:close])
            at = close + 1

    def end(self) -> None:
        if self.kind == "text" and self.held.strip().startswith(("http://", "https://")):
            self._url(self.held.strip(), "")
        self.held = ""

    def _text(self, piece: str) -> None:
        if self.field and piece and sum(map(len, self.value)) < 2000:
            self.value.append(piece)

    def _tag(self, inside: str) -> None:
        if inside[:1] in "?!":
            return
        closing = inside.startswith("/")
        name = inside.lstrip("/").split(None, 1)[0].rstrip("/").lower() if inside.strip("/ ") else ""
        name = name.rsplit(":", 1)[-1]
        if name in ("url", "sitemap"):
            if closing and self.entry == name:
                if self.loc:
                    if name == "url":
                        self._url(self.loc, self.lastmod)
                    elif len(self.children) < 10_000:
                        self.children.append(self.loc)
                self.entry = None
            elif not closing:
                self.entry, self.loc, self.lastmod = name, "", ""
        elif name in ("loc", "lastmod") and self.entry:
            if closing and self.field == name:
                value = html.unescape("".join(self.value)).strip()[:600]
                if name == "loc":
                    self.loc = value
                else:
                    self.lastmod = value[:40]
                self.field = None
            elif not closing:
                self.field, self.value = name, []

    def _url(self, loc: str, lastmod: str) -> None:
        self.urls.append((loc, lastmod))
        if len(self.urls) >= self.max_urls:
            self.full = True


def match_urls(entries: list[tuple[str, str]], wanted: str, limit: int) -> tuple[list[dict], int]:
    """(the best `limit` entries for the filter words, how many matched). An entry fits by the words of its
    address; more words first, then the newest `lastmod`, then sitemap order."""
    words = [w for w in re.split(r"[\s,]+", wanted.lower()) if w][:MAX_WORDS]
    scored = []
    for i, (url, lastmod) in enumerate(entries):
        if words:
            text = unquote(url).lower()
            hit = sum(1 for w in words if w in text)
            if not hit:
                continue
        else:
            hit = 0
        scored.append((-hit, not lastmod, _negated(lastmod), i))
    scored.sort()
    return [{"url": entries[i][0], **({"lastmod": entries[i][1]} if entries[i][1] else {})}
            for *_, i in scored[:limit]], len(scored)


def _negated(lastmod: str) -> tuple:
    return tuple(-ord(c) for c in lastmod[:25])


# --- the collected copy of a website source -------------------------------------------------------

def pages_csv(project, source: dict) -> list[dict]:
    folder = str(source.get("dir", ""))
    if not re.fullmatch(r"[\w-]+", folder):
        return []
    try:
        with (project.sites / folder / "pages.csv").open(encoding="utf-8", newline="") as handle:
            return [row for row in csv.DictReader(handle) if row.get("url")]
    except (OSError, csv.Error, UnicodeError):
        return []


def stale_hint(fetched_at: str, state: str, now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now()
    try:
        days = (now - dt.datetime.fromisoformat(fetched_at)).days
    except (TypeError, ValueError):
        days = None
    if state == "stale":
        return "지난 동기화에서 다시 읽지 못해 더 이전 사본입니다. 지금 페이지를 read_web 으로 확인하라"
    if days is None:
        return "모은 때를 모릅니다. 지금 페이지를 read_web 으로 확인하라"
    if days >= STALE_DAYS:
        return f"모은 지 {days}일: 지금 페이지와 다를 수 있다. read_web 으로 확인하라"
    return "오늘 모음" if days <= 0 else f"모은 지 {days}일"


def _snippet(content: str, query: str, size: int = 300) -> str:
    lines = [line for line in str(content or "").split("\n")
             if line.strip() and not line.startswith("URL: ") and not line.startswith("# ")]
    text = " ".join(" ".join(lines).split())
    asked = [w for w in query.lower().split() if len(w) >= 2]
    low = text.lower()
    at = min((low.find(w) for w in asked if low.find(w) >= 0), default=0)
    begin = max(at - size // 3, 0)
    return text[begin:begin + size]


def collected(project, source: dict, query: str, limit: int) -> list[dict]:
    """The stored pages of one website source that fit `query`, best first:
    [{"url", "title", "fetched_at", "state", "snippet", "by"}]. Never a request to the site."""
    from . import vectors
    from .db import run_query
    from .ingest import lit

    rows = pages_csv(project, source)
    by_path = {Path(row.get("path") or "").name: row for row in rows if row.get("path")}
    if not by_path:
        return []
    name = source["name"]
    by_words: list[dict] = []
    if project.warehouse.is_file():
        asked = query[:500].replace("\0", " ").replace("'", "''")
        try:
            found = run_query(project.warehouse,
                              f"SELECT source, path, start_line, content FROM docs.search('{asked}') "
                              f"WHERE source = {lit(name)} LIMIT 60", max_rows=60)["rows"]
            by_words = [{"source": s, "path": p, "start_line": n, "content": c} for s, p, n, c in found]
        except Exception:  # no warehouse of this shape: the titles below still count
            by_words = []
    try:
        by_meaning = vectors.similar(project, query, [name], limit=30)
    except Exception:
        by_meaning = []
    fused = vectors.fuse(by_words, by_meaning, 60) if (by_words or by_meaning) else []
    out: dict[str, dict] = {}
    for item in fused:
        row = by_path.get(Path(str(item.get("path") or "")).name)
        if row is None or row["url"] in out:
            continue
        out[row["url"]] = {"url": row["url"], "title": row.get("title") or "", "fetched_at": row.get("fetched_at") or "",
                           "state": row.get("state") or "", "snippet": _snippet(item.get("content") or "", query),
                           "by": item.get("by", "words")}
    # The address and title of every stored page, for pages the words of the text do not reach.
    asked = set(tokens(query))
    if asked and len(out) < limit:
        scored = []
        for i, row in enumerate(rows):
            words = set(tokens(unquote(urlsplit(row["url"]).path) + " " + (row.get("title") or "")))
            if hit := len(asked & words):
                scored.append((-hit, i))
        for _, i in sorted(scored):
            row = rows[i]
            if row["url"] not in out:
                out[row["url"]] = {"url": row["url"], "title": row.get("title") or "",
                                   "fetched_at": row.get("fetched_at") or "", "state": row.get("state") or "",
                                   "snippet": "", "by": "title"}
    return list(out.values())[:limit]
