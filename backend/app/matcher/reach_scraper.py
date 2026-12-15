"""
Scrape trustee roles from Reach Volunteering's public listings.

Reach (https://reachvolunteering.org.uk) is the spine of UK trustee
advertising — every role is publicly listed with structured filters
(skill, cause, location, time commitment), no login wall, no JS-only
content. This scraper hits their /search/opportunities page filtered
to opportunity type 435 ("Trustee"), walks the pagination, and writes
one row per role to outputs/reach_trustee_roles.csv.

For the M0 advertised-roles deliverable, the listings page itself has
enough fields (role title, role URL, charity, location, time
commitment, description snippet). Future iterations may follow each
/opp/ link to grab full role details (skills required, closing date,
full description) — but that's a 5x request multiplier and not needed
to prove the mechanic.

Run examples:

    # Scrape just the first page (good first run, ~8 roles)
    python src\\reach_scraper.py --max-pages 1

    # Full sweep across all pages
    python src\\reach_scraper.py
"""

import argparse
import csv
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url
from website_scanner import _http_get

# Closing-date pattern. Catches phrases like "Deadline: 4 May 2026",
# "Closing date 15 June 2026", "applications close by 30 April".
_CLOSING_DATE_RE = re.compile(
    r"(?:closing\s+date|deadline|applications?\s+(?:close|by)|apply\s+by|"
    r"closes\s+on|closes)"
    r"[\s:]+"
    r"(\d{1,2}(?:st|nd|rd|th)?\s+\w+(?:\s+\d{2,4})?|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


# Trustee-only listings URL. Type ID 435 = "Trustee" on Reach.
LISTINGS_BASE_URL = (
    "https://reachvolunteering.org.uk/search/opportunities"
    "?field_term_opportunity_type%5B435%5D=435"
    "&sort_by=search_api_relevance_1"
)

REACH_BASE = "https://reachvolunteering.org.uk"

OUTPUT_PATH = Path("outputs/reach_trustee_roles.csv")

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
]


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    charity_url: Optional[str] = None
    location: Optional[str] = None
    time_commitment: Optional[str] = None
    closing_date: Optional[str] = None
    description: Optional[str] = None


def parse_card(article: Tag) -> Role:
    """Parse one <article class='teaser--opportunity'> into a Role."""
    role = Role()

    pre_title = article.select_one(".teaser__pre-title a")
    if pre_title:
        role.charity_name = pre_title.get_text(strip=True)
        role.charity_url = abs_url(pre_title.get("href"), REACH_BASE)

    title = article.select_one(".teaser__title a")
    if title:
        role.role_title = title.get_text(strip=True)
        role.role_url = abs_url(title.get("href"), REACH_BASE)

    # Chips: first is typically location/format, second is time commitment.
    # Reach uses colour classes (chip--magenta / chip--yellow) but order is
    # what we really rely on. Some cards have a third chip (e.g. an
    # alternative time commitment) — we capture all chip texts so we can
    # strip them from the description below, even though we only surface
    # the first two as structured fields.
    chip_texts = [c.get_text(strip=True) for c in article.select(".chip-grid .chip")]
    if len(chip_texts) > 0:
        role.location = chip_texts[0]
    if len(chip_texts) > 1:
        role.time_commitment = chip_texts[1]

    # Description: try a few likely class names first; if none match,
    # fall back to "subtract the structured fields from the article's
    # full text". This is robust even if Reach changes the description
    # wrapper, because the structured fields are always extracted first.
    description_text = None
    for selector in (
        ".teaser__body",
        ".teaser__description",
        ".teaser__summary",
        ".field--name-field-description",
        ".views-field-body",
    ):
        el = article.select_one(selector)
        if el:
            description_text = el.get_text(separator=" ", strip=True)
            break

    if not description_text:
        full_text = " ".join(article.get_text(separator=" ", strip=True).split())
        # Strip the parts we already know about. Charity / title first, then
        # ALL chips (some cards have a 3rd "alternative time" chip that
        # otherwise leaks into the description).
        for part in [role.charity_name, role.role_title] + chip_texts:
            if part:
                full_text = full_text.replace(part, "", 1)
        description_text = full_text.strip()

    if description_text:
        # Collapse whitespace and cap length so the CSV stays readable.
        description_text = " ".join(description_text.split())
        role.description = description_text[:500]

        # Try to extract a closing date if it's mentioned in the body.
        closing_match = _CLOSING_DATE_RE.search(description_text)
        if closing_match:
            role.closing_date = closing_match.group(1).strip()

    return role


def scrape_listings_page(page: int) -> tuple[list[Role], bool]:
    """Fetch one listings page and return (roles, has_more).

    `has_more` is True if a "next page" link is present in the pager.
    """
    url = f"{LISTINGS_BASE_URL}&page={page}"
    print(f"  fetching page {page} ({url[:90]}...)")

    final_url, status, html, error = _http_get(url)
    if error or not html:
        print(f"    ERROR: {error}")
        return [], False

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("article.teaser--opportunity")
    roles = [parse_card(c) for c in cards]

    # Pagination. Reach uses standard Drupal pager — next-page link has
    # rel="next" or contains a page= URL strictly higher than the current.
    next_link = soup.find("a", rel="next")
    if not next_link:
        # Fallback: look for any pager link with page > current.
        for a in soup.select(".pager a, nav a"):
            href = a.get("href", "")
            if f"page={page + 1}" in href:
                next_link = a
                break
    has_more = next_link is not None

    print(f"    {len(roles)} roles parsed; has_more={has_more}")
    return roles, has_more


def scrape_all(max_pages: Optional[int] = None) -> list[Role]:
    """Walk pages until exhausted (or max_pages hit)."""
    roles: list[Role] = []
    page = 0
    while True:
        if max_pages is not None and page >= max_pages:
            print(f"  hit max_pages={max_pages}, stopping.")
            break
        page_roles, has_more = scrape_listings_page(page)
        roles.extend(page_roles)
        if not page_roles or not has_more:
            break
        page += 1
        # Polite small delay between pages — we're scraping a charity
        # sector site, no need to hammer.
        time.sleep(1.0)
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
                "source": "reach",
                "scraped_at": timestamp,
            })


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Scrape Reach Volunteering trustee opportunities."
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Stop after N pages. Useful for first runs (e.g. --max-pages 1).",
    )
    args = parser.parse_args()

    print("=" * 70)
    print("  REACH TRUSTEE-ROLES SCRAPER")
    print("=" * 70)
    started = time.time()

    roles = scrape_all(max_pages=args.max_pages)

    elapsed = time.time() - started
    write_csv(roles)

    print()
    print("=" * 70)
    print(f"  Done in {elapsed:.1f}s — {len(roles)} roles → {OUTPUT_PATH}")
    print("=" * 70)

    # Show the first 3 roles to give a quick eyeball-check at end of run.
    print()
    print("First three roles parsed:")
    for r in roles[:3]:
        print(f"  - {r.role_title}  /  {r.charity_name}")
        print(f"    {r.location}  |  {r.time_commitment}")
        if r.description:
            print(f"    {r.description[:140]}...")
        print(f"    {r.role_url}")
        print()


if __name__ == "__main__":
    main()
