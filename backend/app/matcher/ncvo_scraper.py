"""
Scrape trustee roles from NCVO Jobs (https://jobs.ncvo.org.uk).

NCVO Jobs is powered by CharityJob — same backend, different skin.
This scraper walks the trustee-keyword listings, parses each
`div.content` card, and writes one row per role to
`outputs/ncvo_trustee_roles.csv`.

CSV column order matches `outputs/reach_trustee_roles.csv` so the two
sources can be combined later for downstream matching, with two
NCVO-specific columns appended (posted_date, salary).

Card structure (discovered via src/explore_ncvo.py):

    <div class="content">                                  ← outer card
      <div>
        <div class="title search-result-title">
          <h3><a href="/Jobs/.../<id>?isVolunteerSearch=True">ROLE TITLE</a></h3>
          <span class="recruiter">CHARITY NAME</span>
          <p>SALARY / "Unpaid role" status</p>
        </div>
        <div class="header">  <!-- charity logo --> </div>
      </div>
      <div class="body">
        <div class="job-details">
          <p>DESCRIPTION  <a class="readcolour" href="...">Read more</a></p>
        </div>
      </div>
      <div class="closing"><span>Posted:</span> <span class="date">DATE</span></div>
      <div class="closing"><span>Closing:</span> <span class="date">DATE</span></div>
    </div>

Run examples:
    python src\\ncvo_scraper.py --max-pages 1
    python src\\ncvo_scraper.py
"""

import argparse
import csv
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url, clean_text, is_voluntary_role
from website_scanner import _http_get

NCVO_BASE = "https://jobs.ncvo.org.uk"

# NCVO Jobs has no role-type filter (only a free-text keyword search),
# so we run several searches in turn and dedupe across them. This
# catches roles that don't have "trustee" in the title — e.g. a pure
# "Treasurer" or "Chair of the Board" listing.
SEARCH_KEYWORDS = (
    "trustee",
    "treasurer",
    "chair",
    "board member",
    "non-executive",
    "governance",
)


def _listings_url(keyword: str, page: int = 0) -> str:
    """URL for the listings page for one keyword + page number."""
    # The keyword goes through urlencoding via simple replacement of
    # spaces with '+'. NCVO accepts that style.
    keyword_param = keyword.replace(" ", "+")
    base = f"https://jobs.ncvo.org.uk/?keywords={keyword_param}&sort=keyword"
    if page > 0:
        base = f"{base}&page={page}"
    return base


# Voluntary/paid classification + salary regex now live in
# src/scraper_utils.py — see imports above.

OUTPUT_PATH = Path("outputs/ncvo_trustee_roles.csv")

# Match Reach's CSV column order so the two sources can be combined later;
# NCVO-specific extras (posted_date, salary) are appended at the end.
OUTPUT_FIELDS = [
    "role_title",
    "charity_name",
    "location",
    "time_commitment",
    "closing_date",
    "description",
    "role_url",
    "charity_url",
    "source",
    "scraped_at",
    "posted_date",
    "salary",
]


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    charity_url: Optional[str] = None
    location: Optional[str] = None         # not on NCVO listing page; left blank
    time_commitment: Optional[str] = None  # NCVO doesn't expose this
    posted_date: Optional[str] = None
    closing_date: Optional[str] = None
    salary: Optional[str] = None
    description: Optional[str] = None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one <div class='content'> card into a Role.

    Returns None if essential fields (role title or URL) couldn't be
    extracted — better to skip a malformed card than emit a junk row.
    """
    role = Role()

    title_section = card.select_one(".title.search-result-title")
    if title_section:
        h3_link = title_section.select_one("h3 a")
        if h3_link:
            role.role_title = clean_text(h3_link.get_text())
            role.role_url = abs_url(h3_link.get("href"), NCVO_BASE)

        recruiter = title_section.select_one(".recruiter")
        if recruiter:
            role.charity_name = clean_text(recruiter.get_text())

        # The salary/unpaid <p> is the only direct child <p> of title_section.
        for p in title_section.find_all("p", recursive=False):
            role.salary = clean_text(p.get_text())
            break

    # Description body. Remove the embedded "Read more" link before
    # extracting text so it doesn't pollute the description.
    desc_p = card.select_one(".body .job-details p")
    if desc_p:
        # Work on a copy so we don't mutate the soup (matters if a caller
        # iterates over the same soup more than once, e.g. on retries).
        desc_copy = BeautifulSoup(str(desc_p), "html.parser")
        for read_more in desc_copy.find_all("a", class_="readcolour"):
            read_more.decompose()
        text = clean_text(desc_copy.get_text(separator=" ", strip=True))
        if text:
            role.description = text[:500]

    # Date rows. NCVO emits two `.closing` divs per card — one for "Posted:"
    # and one for "Closing:". The label is the first <span>, the value is
    # `<span class="date">DATE</span>`.
    for closing_div in card.select(".closing"):
        label_span = closing_div.find("span")
        date_span = closing_div.select_one(".date")
        if not (label_span and date_span):
            continue
        label = label_span.get_text(strip=True).lower()
        date_value = clean_text(date_span.get_text())
        if "post" in label:
            role.posted_date = date_value
        elif "clos" in label:
            role.closing_date = date_value

    if not role.role_title or not role.role_url:
        return None
    return role


def scrape_listings_page(keyword: str, page: int) -> tuple[list[Role], bool]:
    """Fetch one listings page (one keyword × one page) and return (roles, has_more)."""
    url = _listings_url(keyword, page)

    print(f"  fetching {keyword!r} page {page}")
    final_url, status, html, error = _http_get(url)
    if error or not html:
        print(f"    ERROR: {error}")
        return [], False

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("div.content")

    # Filter out non-card .content divs (NCVO uses .content as a generic
    # wrapper class in places). Real cards always contain a .title link
    # to /Jobs/.
    role_cards = [
        c for c in cards
        if c.select_one(".title.search-result-title h3 a[href*='/Jobs/']")
    ]

    parsed = [parse_card(c) for c in role_cards]
    parsed = [r for r in parsed if r is not None]

    # Dedupe within a page by role_url (occasional duplicate cards).
    seen = set()
    deduped: list[Role] = []
    for r in parsed:
        if r.role_url in seen:
            continue
        seen.add(r.role_url)
        deduped.append(r)

    # Pagination — if the page contains a link with `page=<page+1>`, more pages exist.
    next_page = page + 1
    next_marker = f"page={next_page}"
    has_more = any(
        next_marker in (a.get("href") or "")
        for a in soup.find_all("a", href=True)
    )

    print(f"    {len(deduped)} roles parsed; has_more={has_more}")
    return deduped, has_more


def _fetch_role_details(url: str) -> dict:
    """Fetch one role's detail page and extract structured fields the
    listing card doesn't expose.

    NCVO/CharityJob detail pages structure key role facts inside a
    `<li>Label <span>VALUE</span></li>` pattern. We pull the
    location specifically because it's the field that makes the
    biggest difference to Robin's geography filter — listing cards
    don't show it at all.

    Returns a dict of whatever fields were found, or {} on any error.
    A failed detail fetch never crashes the run — just leaves the
    listing-only fields in place.
    """
    final_url, status, html, error = _http_get(url)
    if error or not html:
        return {}

    soup = BeautifulSoup(html, "html.parser")
    details: dict = {}

    # Location: <li>Location <span>VALUE</span></li>
    # The label "Location " is the first text node inside the <li>;
    # the value is in a child <span>.
    for li in soup.find_all("li"):
        # The list of strings includes whitespace nodes — find the
        # first non-empty one and check it's "Location".
        first_string = next(
            (s for s in li.strings if s.strip()),
            None,
        )
        if first_string is None:
            continue
        if first_string.strip().lower() != "location":
            continue
        span = li.find("span")
        if span:
            location_value = " ".join(span.get_text(separator=" ", strip=True).split())
            if location_value:
                details["location"] = location_value
                break

    return details


def scrape_all(
    max_pages: Optional[int] = None,
    fetch_details: bool = True,
) -> list[Role]:
    """Run all keyword searches in sequence, dedupe across them, filter
    out paid jobs, and (optionally) enrich with detail-page locations.

    Returns the full list of voluntary trustee/governance roles found
    on NCVO across every search keyword.
    """
    seen_urls: set[str] = set()
    roles: list[Role] = []
    rejected_paid = 0

    for keyword in SEARCH_KEYWORDS:
        print(f"\nSearching keyword: {keyword!r}")
        page = 0
        while True:
            if max_pages is not None and page >= max_pages:
                print(f"  hit max_pages={max_pages}, stopping this keyword.")
                break
            page_roles, has_more = scrape_listings_page(keyword, page)

            for role in page_roles:
                if not role.role_url or role.role_url in seen_urls:
                    continue
                if not is_voluntary_role(role.salary):
                    rejected_paid += 1
                    continue
                seen_urls.add(role.role_url)
                roles.append(role)

            if not page_roles or not has_more:
                break
            page += 1
            time.sleep(1.0)

    print()
    print(f"Across {len(SEARCH_KEYWORDS)} keyword searches:")
    print(f"  unique voluntary roles kept:    {len(roles)}")
    print(f"  paid roles rejected:            {rejected_paid}")

    # Enrich each role with its detail-page location. Doubles the
    # request count (one per role) but makes geography filtering
    # actually work for NCVO matches downstream.
    if fetch_details and roles:
        print()
        print(f"Enriching {len(roles)} roles with detail-page data (location)...")
        n_with_location = 0
        for i, role in enumerate(roles, start=1):
            if not role.role_url:
                continue
            extra = _fetch_role_details(role.role_url)
            if "location" in extra:
                role.location = extra["location"]
                # Some NCVO listing cards put location text INSIDE the
                # same <p> as salary, so the listing-stage salary value
                # ends up containing both ("Unpaid role, expenses paid…
                # London, Greater London"). Now that we have a clean
                # canonical location from the detail page, strip it out
                # of the salary so the CSV column is just salary.
                #
                # Detail-page location often carries a working-mode
                # suffix ("(Hybrid)", "(Remote)", "(On-site)") that the
                # listing-card location does NOT have, so an exact
                # substring strip misses it. We strip the parenthetical
                # suffix off the location before searching the salary.
                if role.salary:
                    place_only = re.sub(r"\s*\([^)]*\)\s*$", "", role.location).strip()
                    if place_only and place_only in role.salary:
                        cleaned = role.salary.replace(place_only, "")
                        cleaned = cleaned.rstrip(",.…- ").strip()
                        role.salary = cleaned or None
                n_with_location += 1
            if i % 10 == 0 or i == len(roles):
                print(f"  enriched {i}/{len(roles)}  ({n_with_location} with location)")
            time.sleep(0.5)
        print(f"  done — {n_with_location}/{len(roles)} roles got a location field")

    return roles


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
                "time_commitment": r.time_commitment,
                "closing_date": r.closing_date,
                "description": r.description,
                "role_url": r.role_url,
                "charity_url": r.charity_url,
                "source": "ncvo",
                "scraped_at": timestamp,
                "posted_date": r.posted_date,
                "salary": r.salary,
            })


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape NCVO Jobs trustee roles.")
    parser.add_argument(
        "--max-pages", type=int, default=None,
        help="Stop after N pages. Useful for first runs (--max-pages 1).",
    )
    parser.add_argument(
        "--no-details", action="store_true",
        help="Skip the per-role detail-page fetch. Faster but leaves "
             "the location field empty, so downstream geography filtering "
             "won't work properly for NCVO matches.",
    )
    args = parser.parse_args()

    print("=" * 70)
    print("  NCVO TRUSTEE-ROLES SCRAPER")
    print("=" * 70)
    started = time.time()

    roles = scrape_all(max_pages=args.max_pages, fetch_details=not args.no_details)

    elapsed = time.time() - started
    write_csv(roles)

    print()
    print("=" * 70)
    print(f"  Done in {elapsed:.1f}s — {len(roles)} roles → {OUTPUT_PATH}")
    print("=" * 70)
    print()
    print("First three roles parsed:")
    for r in roles[:3]:
        print(f"  - {r.role_title}  /  {r.charity_name}")
        print(f"    salary: {r.salary or 'n/a'}  |  closes: {r.closing_date or 'n/a'}  |  posted: {r.posted_date or 'n/a'}")
        if r.description:
            print(f"    {r.description[:140]}...")
        print(f"    {r.role_url}")
        print()


if __name__ == "__main__":
    main()
