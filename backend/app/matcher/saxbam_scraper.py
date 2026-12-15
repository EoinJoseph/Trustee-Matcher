"""
Scrape trustee / chair / NED / board roles from Saxton Bampfylde's
public candidate-opportunities board (https://roles.saxbam.com/).

Why this scraper exists:
    Saxton Bampfylde is a long-standing UK exec search firm with a
    strong charity board practice. Like Odgers, they handle senior
    trustee placements (university council members, charity chairs,
    cathedral chapter members, schools-trust trustees) that almost
    never appear on public job boards.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/saxbam_roles.html`):

The roles.saxbam.com page server-renders all currently-open
opportunities as `<div class="adlist-card">` blocks inside the page
body (no iframe, no JS-rendered SPA). Each card has the following
structure:

    <div class="adlist-card">
      <div class="adlist-section1">
        <img class="adlist-image" alt="..." src="..."/>
      </div>
      <div class="adlist-section2">
        <h2 class="adlist-role">Role Title, Org (REFCODE)</h2>
        <p class="adlist-company">Org Name</p>
      </div>
      <div class="adlist-section3">
        <p class="adlist-closingdatetime">Closing Date: 18/05/2026 12:00</p>
        <p class="adlist-sector">Arts, Culture & Creative Industries,Board</p>
      </div>
      <a class="adlist-link" href="/advert-details/?id=...">View advert</a>
    </div>

The board lists every role Saxton Bampfylde is recruiting for —
including paid C-suite hires (CEOs, Directors of Operations) which
are NOT relevant to Step on Board. We filter to trustee-shaped
titles using the same regex pattern as the Odgers / artsjobs
scrapers (chair / trustee / NED / governor / council member /
committee member).

Output is `outputs/saxbam_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/saxbam_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/saxbam_scraper.py --fixture outputs/exec_search_html_samples/saxbam_roles.html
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

SAXBAM_BASE = "https://roles.saxbam.com"
LISTINGS_URL = f"{SAXBAM_BASE}/"

# IMPORTANT — wrong-URL diagnosis (5 May 2026):
# We initially built this scraper against
#     https://www.saxbam.com/appointments/
# which Eoin's "View Page Source" had captured 25 cards from when
# he saved the original fixture. The live page at THAT URL no longer
# renders listings — it's a near-empty landing page now. Saxton
# Bampfylde have moved their listings to a separate subdomain:
#     https://roles.saxbam.com/
# A whole afternoon was burned escalating from headers → curl_cffi
# TLS impersonation → Playwright, all because the URL was wrong.
# Once we hit the correct URL, plain httpx works fine — the new
# page is server-rendered, no JS needed.
#
# Same lesson as Odgers: exec-search firms often host listings on
# a separate subdomain (or third-party ATS), with the main marketing
# site just linking to them. Always verify the actual URL where
# listings live before building a scraper.

OUTPUT_PATH = Path("outputs/saxbam_trustee_roles.csv")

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


# Same trustee-shape regex used by the Odgers scraper. Kept duplicated
# (rather than centralised in scraper_utils) to keep each scraper's
# title-filtering decisions explicit and easy to audit per-firm.
_TRUSTEE_SHAPED_TITLE_RE = re.compile(
    r"\b("
    r"trustee|trustees|"
    r"chair|chairperson|chairs|"
    r"board\s+member|board\s+director|board\s+governor|board\s+governors|"
    r"non[\s-]?executive|non[\s-]?exec|ned|"
    r"governance|governor|governors|"
    r"council\s+member|"
    r"committee\s+member|"
    r"member\s+of\s+council|"  # Saxton Bampfylde-specific phrasing,
                               # e.g. "External Member of Council,
                               # University of Oxford".
    r"treasurer|"
    r"audit\s+(?:committee\s+)?members?|"
    r"co[\s-]?opted\s+(?:trustees?|members?|directors?)"
    r")\b",
    re.IGNORECASE,
)


# Closing date in the card is prefixed with "Closing Date: " — strip
# that and keep the remainder so the date format is consistent with
# what the date-classifier downstream expects.
_CLOSING_DATE_PREFIX_RE = re.compile(r"^\s*closing\s+date:\s*", re.IGNORECASE)


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    charity_url: Optional[str] = None
    location: Optional[str] = None
    time_commitment: Optional[str] = None
    closing_date: Optional[str] = None
    salary: Optional[str] = None
    description: Optional[str] = None
    sector: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    """True if the role title matches the trustee-shape regex.

    Saxton Bampfylde tags board-level roles with sector="Board" in
    addition to using trustee vocabulary in the title — either signal
    would catch the same set of roles in the saved fixture. We use
    the title regex as the primary filter for consistency with the
    other scrapers.
    """
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _strip_closing_prefix(text: Optional[str]) -> Optional[str]:
    """Turn "Closing Date: 18/05/2026 12:00" into "18/05/2026 12:00".
    Returns None on empty input.
    """
    if not text:
        return None
    return _CLOSING_DATE_PREFIX_RE.sub("", text).strip() or None


# Saxbam renamed their card classes from `adlist-*` to `rolelist-*`
# some time between June and November 2026 (found 3 Nov 2026 when the
# Sources panel showed 0 roles). Match either prefix so a rename back,
# or a half-migrated page, doesn't silently zero the source again.
_PREFIXES = ("rolelist", "adlist")


def _find(card: Tag, suffix: str, tag: Optional[str] = None) -> Optional[Tag]:
    for prefix in _PREFIXES:
        el = card.find(tag, class_=f"{prefix}-{suffix}") if tag else card.find(
            class_=f"{prefix}-{suffix}"
        )
        if el is not None:
            return el
    return None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="rolelist-card">` (formerly `adlist-card`)
    block into a Role.

    Returns None for cards missing both a title and a link — those
    are safer to drop than to emit half-formed.
    """
    role = Role()

    title_el = _find(card, "role")
    if title_el:
        role.role_title = clean_text(title_el.get_text(" ", strip=True))

    company_el = _find(card, "company")
    if company_el:
        role.charity_name = clean_text(company_el.get_text(" ", strip=True))

    closing_el = _find(card, "closingdatetime")
    if closing_el:
        role.closing_date = _strip_closing_prefix(
            closing_el.get_text(" ", strip=True),
        )

    sector_el = _find(card, "sector")
    if sector_el:
        role.sector = clean_text(sector_el.get_text(" ", strip=True))

    link = _find(card, "link", "a")
    if link:
        role.role_url = abs_url(link.get("href"), SAXBAM_BASE)

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all listing cards from a saved or freshly-fetched HTML
    string. Exposed separately from the live-fetch flow so tests can
    drive parsing off a stable fixture.
    """
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all(class_=[f"{p}-card" for p in _PREFIXES])
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def scrape_listings_page() -> list[Role]:
    """Fetch + parse the Saxton Bampfylde candidate-opportunities page
    at https://roles.saxbam.com/.

    Server-rendered, no JS / TLS-fingerprint hoops needed — plain
    httpx works. The earlier-attempted Playwright dance was solving
    the wrong problem (we'd been fetching the wrong URL).
    """
    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        return []

    return parse_html(html)


def scrape_all() -> list[Role]:
    """Top-level entry point. Fetches the board, filters to
    trustee-shaped titles, returns a list of roles ready for CSV.
    """
    all_roles = scrape_listings_page()
    rejected_non_trustee = 0

    kept: list[Role] = []
    for role in all_roles:
        if not _is_trustee_shaped(role.role_title):
            rejected_non_trustee += 1
            continue
        kept.append(role)

    print()
    print("Listings sweep:")
    print(f"  total roles on board:                      {len(all_roles)}")
    print(f"  trustee-shaped roles kept:                 {len(kept)}")
    print(f"  non-trustee-shape roles rejected:          {rejected_non_trustee}")

    return kept


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to `outputs/saxbam_trustee_roles.csv`."""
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
                "source": "saxbam",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": r.sector,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> None:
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
              f"{len(kept)} trustee-shaped.")
    else:
        kept = scrape_all()

    write_csv(kept)


if __name__ == "__main__":
    main()
