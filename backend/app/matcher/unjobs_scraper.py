"""
Scrape trustee / chair / NED roles from UN Jobs (unjobs.org) UK listings.

Why this scraper exists:
    UN Jobs is an aggregator of UN-system, international NGO, and
    development-sector job postings. Their UK page lists ~25
    roles per page across ~350 total UK vacancies — mostly paid
    UN/NGO positions, but occasionally board-shape appointments
    (NHS trust NEDs that happen to involve UN-affiliated bodies,
    international charity governance roles, etc.).

    Trustee-shape volume is typically 0-3 roles out of the ~25
    on page 1. We accept zero-yield today on the basis that the
    source is in TU's original list and may surface a high-value
    role on any given day. The exit-code-0-with-empty-CSV
    contract handles this gracefully.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/unjobs_uk.html`):

    <div class="job">
      <a href="https://unjobs.org/vacancies/<id>">
        Role Title, Location
      </a>
      <br/>
      Organisation Name
      <br/>
      Updated: <date>
    </div>

Strict trustee-shape filter — most UN Jobs UK listings are paid.
Without the filter the scraper would dump 25 paid jobs/page into
the matcher.

Output is `outputs/unjobs_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/unjobs_scraper.py
"""

from __future__ import annotations

import argparse
import csv
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url, clean_text
from website_scanner import _http_get

UNJOBS_BASE = "https://unjobs.org"
LISTINGS_URL = f"{UNJOBS_BASE}/duty_stations/united-kingdom"

# UN Jobs sits behind Cloudflare. The default
# TrusteesUnlimitedMatcher/0.1 UA gets through today but
# Cloudflare's heuristics can change without warning. Pre-empt
# by sending a browser UA, same approach as Guardian / Saxton
# Bampfylde. (Added 27 May 2026 after the production "scrapers
# returning 0" investigation flagged this site as one of four
# silent ones.)
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/unjobs_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/unjobs_response_dump.html"
)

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
    "salary",
    "sector",
]

_TRUSTEE_SHAPED_TITLE_RE = re.compile(
    r"\b("
    r"trustees?|chairs?|chairperson|"
    r"board\s+members?|board\s+directors?|board\s+governors?|"
    r"non[\s-]?executive|non[\s-]?exec|ned|"
    r"governance|governors?|treasurer|"
    r"council\s+members?|committee\s+members?|"
    r"audit\s+(?:committee\s+)?members?|"
    r"co[\s-]?opted\s+(?:trustees?|members?|directors?)"
    r")\b",
    re.IGNORECASE,
)


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    location: Optional[str] = None
    organisation: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="job">` into a Role.

    UN Jobs' card format is comma-separated 'Title, Location' on the
    anchor text, with organisation on the next line of the card.
    """
    role = Role()

    link = card.find("a", href=re.compile(r"/vacancies/\d+"))
    if link is None:
        return None

    role.role_url = abs_url(link.get("href"), UNJOBS_BASE)
    raw_text = clean_text(link.get_text(" ", strip=True))

    # The anchor text is "Title, Location" — split on the last comma
    # to be defensive against role titles that contain commas.
    if raw_text and "," in raw_text:
        title_part, _, location_part = raw_text.rpartition(",")
        role.role_title = title_part.strip() or None
        role.location = location_part.strip() or None
    else:
        role.role_title = raw_text or None

    # Organisation: the next text-bearing child after the link.
    # The card structure is: <a>..</a><br/>OrgName<br/>Updated:...
    # We walk the card's text nodes after the anchor.
    found_link = False
    for child in card.descendants:
        if not found_link:
            if child is link:
                found_link = True
            continue
        if hasattr(child, "name") and child.name:
            continue
        text = str(child).strip()
        if text and not text.lower().startswith("updated"):
            role.organisation = text
            break

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all `.job` cards from a UN Jobs UK listings page."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("div", class_="job")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                "charity_name": r.organisation,
                "location": r.location,
                "time_commitment": None,
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "unjobs",
                "scraped_at": timestamp,
                "salary": None,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixture",
        type=Path,
        default=None,
        help="Parse a saved HTML fixture instead of fetching live.",
    )
    args = parser.parse_args()

    if args.fixture:
        if not args.fixture.exists():
            raise SystemExit(f"Fixture not found: {args.fixture}")
        with args.fixture.open(encoding="utf-8") as fh:
            html = fh.read()
        all_roles = parse_html(html)
        kept = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(kept)} trustee-shape.")
        write_csv(kept)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL, user_agent=_BROWSER_UA)
    if error or not html:
        print(f"    ERROR: {error}")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    print(f"    HTTP {status}, {len(html):,} bytes")

    all_roles = parse_html(html)
    kept = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
    print(f"\nLive fetch: {len(all_roles)} cards; {len(kept)} trustee-shape.")

    if len(all_roles) == 0:
        print("    No cards parsed - keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
