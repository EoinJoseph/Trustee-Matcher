"""
Scrape trustee / chair / treasurer / board roles from WorkInCharities
(https://www.workincharities.co.uk/). Added 11 Dec 2026 at Jane Doe's
request.

How, and why this way
---------------------

WorkInCharities' robots.txt disallows its search pages (any URL with
`query=`), but allows `/sitemap.xml` and every `/job/...` page. So we
don't search. We:

1. read the sitemap (about 3,900 job URLs on 11 Dec 2026);
2. keep the URLs whose slug looks like a board role
   (`/job/chair-of-trustees-a9e72e4a`, `/job/trustee-treasurer-...`),
   about 110 that day, and only those the sitemap says changed in the
   last 90 days;
3. open each one (politely, one at a time) and read the schema.org
   `JobPosting` record every job page carries: title, organisation,
   location, posted date, expiry date and the full advert HTML.

The full advert text goes into `description`, so the matcher's advert
reader has nothing more to fetch and All roles can tag skills and causes
from it.

Closing dates: the record's `validThrough` is the listing's expiry
(posted + about 30 days), NOT the application deadline. One advert said
"Application Deadline: End of November" with validThrough in January.
So we only use validThrough to drop expired listings, and take the real
closing date from the advert text (`advert_reader.find_closing_date`),
leaving it blank when the advert doesn't give a date we can read.

Fixtures: backend/tests/fixtures/workincharities_sitemap_2026_12.xml and
workincharities_job_2026_12.html

    python backend/app/matcher/workincharities_scraper.py
    python backend/app/matcher/workincharities_scraper.py --fixture-sitemap s.xml --fixture-job j.html
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from bs4 import BeautifulSoup
from scraper_utils import clean_text
from website_scanner import _http_get

WIC_BASE = "https://www.workincharities.co.uk"
SITEMAP_URL = f"{WIC_BASE}/sitemap.xml"

_ROOT = Path(__file__).resolve().parent.parent.parent.parent
OUTPUT_PATH = _ROOT / "outputs" / "workincharities_trustee_roles.csv"

OUTPUT_FIELDS = [
    "role_title", "charity_name", "location", "time_commitment", "closing_date",
    "description", "role_url", "charity_url", "source", "scraped_at", "salary", "sector",
]

# Only look at sitemap entries changed this recently, and never open more
# than this many pages in one run.
MAX_AGE_DAYS = 90
MAX_PAGES = 250
DELAY_SECONDS = 0.5
DESCRIPTION_LIMIT = 6000

# Slug words that suggest a board role. Matched as whole hyphen-separated
# words, so "wheelchair-accessible-vehicle-driver" doesn't count as "chair".
_SLUG_RE = re.compile(
    r"(?:^|-)(trustees?|treasurer|chair|chairs|chairperson|chairman|chairwoman|"
    r"governors?|non-executive|ned|neds|board)(?:-|$)",
    re.IGNORECASE,
)

# The title, once read, must still look like a board role.
_BOARD_TITLE_RE = re.compile(
    r"\b("
    r"trustees?|chairs?|chairperson|co[\s-]?chair|vice[\s-]?chair|"
    r"board\s+members?|board\s+of\s+trustees?|board\s+directors?|"
    r"non[\s-]?executive|neds?|governors?|treasurer|"
    r"council\s+members?|lay\s+members?|"
    r"(?:sub[\s-]?)?committee\s+members?"
    r")\b",
    re.IGNORECASE,
)
# Paid admin roles that mention the board but aren't board seats.
_NOT_BOARD_RE = re.compile(r"\bclerk\b|\bassistant\b|\bsecretar(y|iat)\b|\bcoordinator\b", re.IGNORECASE)


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    location: Optional[str] = None
    salary: Optional[str] = None
    closing_date: Optional[str] = None
    description: Optional[str] = None
    valid_through: Optional[datetime] = None


# ---------------------------------------------------------------- sitemap

def board_urls_from_sitemap(xml: str, *, now: Optional[datetime] = None,
                            max_age_days: int = MAX_AGE_DAYS) -> list[str]:
    """Job URLs whose slug looks like a board role and changed recently."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max_age_days)
    out: list[str] = []
    seen: set[str] = set()
    for block in re.findall(r"<url>(.*?)</url>", xml, flags=re.S):
        loc = re.search(r"<loc>\s*([^<]+?)\s*</loc>", block)
        if not loc:
            continue
        url = loc.group(1)
        m = re.search(r"/job/([^/?#]+)$", url)
        if not m:
            continue
        # Drop the trailing id ("trustee-34c9aa9b" -> "trustee").
        slug = re.sub(r"-[0-9a-f]{8}$", "", m.group(1).lower())
        if not _SLUG_RE.search(slug):
            continue
        lastmod = re.search(r"<lastmod>\s*([^<]+?)\s*</lastmod>", block)
        if lastmod:
            when = _parse_iso(lastmod.group(1))
            if when is not None and when < cutoff:
                continue
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


# ---------------------------------------------------------------- job page

def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _job_posting(html: str) -> Optional[dict]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return None


def _salary(posting: dict) -> Optional[str]:
    base = posting.get("baseSalary")
    if not isinstance(base, dict):
        return None
    value = base.get("value") or {}
    if not isinstance(value, dict):
        return None
    lo, hi = value.get("minValue"), value.get("maxValue")
    unit = (value.get("unitText") or "").lower()
    if lo is None and hi is None:
        return None
    def fmt(v):
        return f"£{v:,.0f}" if isinstance(v, (int, float)) and v >= 100 else f"£{v}"
    amount = fmt(lo) if lo == hi or hi is None else f"{fmt(lo)} - {fmt(hi)}"
    per = {"year": " per year", "hour": " per hour", "day": " per day", "month": " per month"}.get(unit, "")
    return amount + per


def _location(posting: dict) -> Optional[str]:
    places = posting.get("jobLocation")
    places = places if isinstance(places, list) else [places]
    names = []
    for place in places:
        addr = (place or {}).get("address") if isinstance(place, dict) else None
        if not isinstance(addr, dict):
            continue
        locality = re.sub(r",\s*GB$", "", (addr.get("addressLocality") or "").strip())
        region = (addr.get("addressRegion") or "").strip()
        name = ", ".join(x for x in (locality, region) if x)
        if name and name not in names:
            names.append(name)
    if posting.get("jobLocationType") == "TELECOMMUTE":
        names.append("Remote")
    return "; ".join(names) or None


def parse_job(html: str, url: str) -> Optional[Role]:
    """The JobPosting on one job page, or None if the page has none."""
    posting = _job_posting(html)
    if not posting:
        return None
    desc_html = posting.get("description") or ""
    desc = clean_text(BeautifulSoup(desc_html, "html.parser").get_text("\n", strip=True)) or ""
    org = posting.get("hiringOrganization")
    try:
        from advert_reader import find_closing_date
    except ImportError:  # pragma: no cover
        find_closing_date = None  # type: ignore[assignment]
    title = clean_text(posting.get("title"))
    return Role(
        role_title=title,
        role_url=posting.get("url") or url,
        charity_name=clean_text(org.get("name")) if isinstance(org, dict) else None,
        location=_location(posting),
        salary=_salary(posting),
        closing_date=find_closing_date(desc) if find_closing_date else None,
        description=desc[:DESCRIPTION_LIMIT] or None,
        valid_through=_parse_iso(posting.get("validThrough")),
    )


def keep(role: Optional[Role], *, now: Optional[datetime] = None) -> bool:
    """A live board role: board-shaped title, not an admin post, not expired."""
    if role is None or not role.role_title:
        return False
    if not _BOARD_TITLE_RE.search(role.role_title) or _NOT_BOARD_RE.search(role.role_title):
        return False
    now = now or datetime.now(timezone.utc)
    return role.valid_through is None or role.valid_through >= now


# ---------------------------------------------------------------- run

Fetch = Callable[[str], tuple[Optional[str], Optional[int], Optional[str], Optional[str]]]


def scrape(sitemap_xml: str, fetch: Fetch = _http_get, *, delay: float = DELAY_SECONDS,
           now: Optional[datetime] = None) -> tuple[list[Role], int, int]:
    """(kept roles, board-looking URLs, pages that failed)."""
    urls = board_urls_from_sitemap(sitemap_xml, now=now)[:MAX_PAGES]
    roles: list[Role] = []
    failed = 0
    for i, url in enumerate(urls):
        if i and delay:
            time.sleep(delay)
        _final, _status, html, error = fetch(url)
        if error or not html:
            failed += 1
            continue
        role = parse_job(html, url)
        if keep(role, now=now):
            roles.append(role)  # type: ignore[arg-type]
    return roles, len(urls), failed


def write_csv(roles: list[Role]) -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                "charity_name": r.charity_name,
                "location": r.location,
                "time_commitment": None,
                "closing_date": r.closing_date,
                "description": r.description,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "workincharities",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """0 = written, 2 = sitemap fetch failed, 3 = nothing recognisable."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-sitemap", type=Path, default=None)
    parser.add_argument("--fixture-job", type=Path, default=None,
                        help="Served for every job URL when --fixture-sitemap is given.")
    args = parser.parse_args()

    if args.fixture_sitemap:
        job_html = args.fixture_job.read_text(encoding="utf-8") if args.fixture_job else None
        roles, _n, _f = scrape(
            args.fixture_sitemap.read_text(encoding="utf-8"),
            lambda u: (u, 200, job_html, None) if job_html else (u, 404, None, "HTTP 404"),
            delay=0,
        )
        write_csv(roles)
        return 0

    print(f"  fetching {SITEMAP_URL}")
    _final, status, xml, error = _http_get(SITEMAP_URL)
    if error or not xml:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2
    roles, n_urls, failed = scrape(xml)
    print(f"    HTTP {status}: {n_urls} board-looking job pages, {failed} failed, {len(roles)} live board roles")
    if n_urls == 0 or failed == n_urls:
        print("    Nothing readable - the sitemap or job pages changed. Keeping previous CSV.")
        return 3
    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
