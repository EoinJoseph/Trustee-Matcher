"""
Read the full advert for each recruiter-website role before scoring
(11 Nov 2026).

Why
---

Jane Doe found the matcher missing skills that adverts state plainly,
e.g. Coach Core Foundation's trustee advert names HR, but the matcher
said the role "has no description". The cause: most scrapers only keep
what's on the job board's listing page (title, charity, location, maybe
a one-line teaser). CharityJob, the biggest source, stores no
description at all. The scorer can't match skills it never sees.

What
----

For every role about to be scored whose description is short, this
module:

1. opens the role's own advert page and keeps its main text;
2. follows up to two links that look like a role pack or the charity's
   own careers page ("role description", "candidate pack", "person
   specification", a PDF, ...) and keeps their text too (PDFs included);
3. if the row has no closing date, looks for one in that text, so a
   date that only appears in a downloadable brief still counts.

Results are cached per URL for 14 days in outputs/advert_text_cache.sqlite,
so each advert is fetched once, not once per candidate. No API cost:
this is plain web fetching. It never raises: any failure leaves the row
exactly as it was.
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
CACHE_PATH = _PROJECT_ROOT / "outputs" / "advert_text_cache.sqlite"

MIN_DESCRIPTION_CHARS = 800      # shorter than this → read the full advert
MAX_PAGE_CHARS = 6_000           # per page kept
MAX_COMBINED_CHARS = 10_000      # total description handed to the scorer
MAX_PACK_LINKS = 2
CACHE_TTL_SECONDS = 14 * 24 * 3600
FETCH_TIMEOUT = 20.0
MAX_BYTES = 6 * 1024 * 1024
PER_HOST_CONCURRENCY = 2

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 TrusteeMatcher/1.0"
)

PACK_LINK_RE = re.compile(
    r"role (description|profile|pack|brief|specification|spec)"
    r"|job (description|pack|profile)"
    r"|(recruitment|candidate|application|applicant|information|trustee|appointment) (pack|brief|information|details)"
    r"|person spec"
    r"|further (details|information|particulars)"
    r"|download (the )?(pack|brief|details)",
    re.I,
)
# On another site (the charity's own), these labels are worth one look.
CHARITY_PAGE_RE = re.compile(r"\b(careers|vacanc|jobs|join (us|our board)|trustee|governance|get involved)\b", re.I)
SKIP_HOST_RE = re.compile(
    r"(facebook|twitter|x\.com|linkedin|instagram|youtube|tiktok|google|apple\.com|whatsapp|mailto)", re.I
)
CLOSING_RE = re.compile(
    r"(closing date|application deadline|deadline for applications|applications? (close|closes|must be received)|apply by)"
    r"\s*(is|:|-|–|on)?\s*(?P<date>[^.\n;]{4,45})",
    re.I,
)

Fetcher = Callable[[str], Optional[dict]]


# ---------------------------------------------------------------- fetching

def _main_text_from_html(html: str) -> tuple[str, list[tuple[str, str]]]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    links = []
    for a in soup.find_all("a", href=True):
        label = " ".join(a.get_text(" ", strip=True).split())
        links.append((label or a.get("title") or "", a["href"]))
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "form", "aside", "svg"]):
        tag.decompose()
    candidates = list(soup.find_all(["main", "article"]))
    candidates += soup.find_all(attrs={"class": re.compile(r"(job|vacanc|advert|description|content|details)", re.I)})
    candidates += soup.find_all(attrs={"id": re.compile(r"(job|vacanc|advert|description|content|details)", re.I)})
    best = ""
    for el in candidates:
        t = " ".join(el.get_text(" ", strip=True).split())
        if len(t) > len(best):
            best = t
    if len(best) < 400:
        body = soup.body or soup
        best = " ".join(body.get_text(" ", strip=True).split())
    return best, links


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        parts = []
        for page in reader.pages[:12]:
            parts.append(page.extract_text() or "")
        return " ".join(" ".join(parts).split())
    except Exception:  # noqa: BLE001 — unreadable PDF just contributes nothing
        return ""


_host_locks: dict[str, threading.Semaphore] = {}
_host_locks_guard = threading.Lock()


def _host_sem(host: str) -> threading.Semaphore:
    with _host_locks_guard:
        if host not in _host_locks:
            _host_locks[host] = threading.Semaphore(PER_HOST_CONCURRENCY)
        return _host_locks[host]


def http_fetch(url: str) -> Optional[dict]:
    """GET one URL. Returns {"text", "links", "final_url"} or None."""
    import httpx

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    with _host_sem(parsed.hostname):
        try:
            with httpx.Client(follow_redirects=True, timeout=FETCH_TIMEOUT, headers={"User-Agent": USER_AGENT}) as c:
                r = c.get(url)
        except Exception:  # noqa: BLE001
            return None
        finally:
            time.sleep(0.3)  # be polite to job boards
    if r.status_code >= 400 or len(r.content) > MAX_BYTES:
        return None
    ctype = r.headers.get("content-type", "").lower()
    if "pdf" in ctype or str(r.url).lower().endswith(".pdf"):
        return {"text": _pdf_text(r.content), "links": [], "final_url": str(r.url)}
    if "html" not in ctype and "text" not in ctype:
        return None
    text, links = _main_text_from_html(r.text)
    return {"text": text, "links": links, "final_url": str(r.url)}


# ---------------------------------------------------------------- reading

def _pack_links(page: dict, base_url: str) -> list[str]:
    base_host = (urlparse(base_url).hostname or "").lower()
    picked: list[str] = []
    for label, href in page.get("links") or []:
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(page.get("final_url") or base_url, href)
        host = (urlparse(url).hostname or "").lower()
        if not host or SKIP_HOST_RE.search(host) or url.rstrip("/") == base_url.rstrip("/"):
            continue
        is_pdf = urlparse(url).path.lower().endswith(".pdf")
        on_other_site = host != base_host
        if PACK_LINK_RE.search(label) or is_pdf or (on_other_site and CHARITY_PAGE_RE.search(label + " " + url)):
            if url not in picked:
                picked.append(url)
        if len(picked) >= MAX_PACK_LINKS:
            break
    return picked


def read_advert(url: str, *, fetch: Fetcher = http_fetch) -> Optional[dict]:
    """Full advert text plus any role pack text for one role URL."""
    page = fetch(url)
    if not page or not (page.get("text") or "").strip():
        return None
    packs = []
    for link in _pack_links(page, url):
        sub = fetch(link)
        if sub and len((sub.get("text") or "").strip()) > 200:
            packs.append({"url": link, "text": sub["text"][:MAX_PAGE_CHARS]})
    return {"text": page["text"][:MAX_PAGE_CHARS], "packs": packs}


def find_closing_date(text: str) -> Optional[str]:
    """First closing date mentioned in advert text, if it parses."""
    try:
        from date_utils import parse_closing_date
    except ImportError:  # pragma: no cover
        return None
    for m in CLOSING_RE.finditer(text or ""):
        raw = m.group("date").strip(" :-–")
        # Try progressively shorter prefixes ("5 December 2026 at noon" → "5 December 2026").
        words = raw.split()
        for n in range(min(len(words), 6), 1, -1):
            cand = " ".join(words[:n]).strip(",")
            if parse_closing_date(cand) is not None:
                return cand
    return None


def combine(original: str, advert: dict) -> str:
    parts = []
    if (original or "").strip():
        parts.append(f"[Listing summary]\n{original.strip()}")
    parts.append(f"[Full advert]\n{advert['text']}")
    for p in advert.get("packs") or []:
        parts.append(f"[Role pack / charity page: {p['url']}]\n{p['text']}")
    return "\n\n".join(parts)[:MAX_COMBINED_CHARS]


# ---------------------------------------------------------------- cache

def _open_cache(path: Path) -> Optional[sqlite3.Connection]:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS advert (url TEXT PRIMARY KEY, fetched_at REAL, payload TEXT)")
        return conn
    except sqlite3.Error:
        return None


def enrich(
    rows: list[dict],
    *,
    fetch: Fetcher = http_fetch,
    cache_path: Path = CACHE_PATH,
    max_workers: int = 6,
    now: Optional[float] = None,
) -> dict:
    """Replace short descriptions with the full advert (+ role pack) text,
    in place. Fills a missing closing date from the text when found.
    Returns counts for logging. Never raises."""
    now = now or time.time()
    todo = [
        r for r in rows
        if (r.get("role_url") or "").startswith("http")
        and len((r.get("description") or "").strip()) < MIN_DESCRIPTION_CHARS
    ]
    stats = {"needed": len(todo), "from_cache": 0, "fetched": 0, "failed": 0, "closing_found": 0}
    if not todo:
        return stats

    conn = _open_cache(cache_path)
    lock = threading.Lock()
    results: dict[str, Optional[dict]] = {}
    to_fetch: list[str] = []
    for r in todo:
        url = r["role_url"]
        if url in results or url in to_fetch:
            continue
        hit = None
        if conn is not None:
            try:
                row = conn.execute("SELECT fetched_at, payload FROM advert WHERE url=?", (url,)).fetchone()
                if row and now - row[0] < CACHE_TTL_SECONDS:
                    hit = json.loads(row[1])
            except (sqlite3.Error, ValueError):
                hit = None
        if hit is not None:
            results[url] = hit or None
            stats["from_cache"] += 1
        else:
            to_fetch.append(url)

    def work(url: str) -> None:
        try:
            adv = read_advert(url, fetch=fetch)
        except Exception:  # noqa: BLE001
            adv = None
        with lock:
            results[url] = adv
            stats["fetched" if adv else "failed"] += 1
            if conn is not None:
                try:
                    # Cache failures too (as {}), so a dead link isn't retried every run.
                    conn.execute(
                        "INSERT OR REPLACE INTO advert VALUES (?, ?, ?)", (url, now, json.dumps(adv or {}))
                    )
                    conn.commit()
                except sqlite3.Error:
                    pass

    if to_fetch:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            list(pool.map(work, to_fetch))

    for r in todo:
        adv = results.get(r["role_url"])
        if not adv or not adv.get("text"):
            continue
        r["description"] = combine(r.get("description") or "", adv)
        if not (r.get("closing_date") or "").strip():
            found = find_closing_date(r["description"])
            if found:
                r["closing_date"] = found
                stats["closing_found"] += 1
    if conn is not None:
        conn.close()
    return stats
