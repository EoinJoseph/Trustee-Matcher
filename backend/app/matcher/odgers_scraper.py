"""
Scrape trustee / NED / chair / governor roles from Odgers Berndtson's
public opportunities board (https://opportunities-board.odgersberndtson.com).

Why this scraper exists:
    Odgers Berndtson is a major UK exec search firm with a charity /
    not-for-profit practice. Senior trustee placements (chair of
    council, NHS trust chair, university board governor, NED roles)
    are exactly the kind of senior, unadvertised-on-public-boards
    positions that researchers building Step on Board shortlists for
    senior candidates (Big Four partners, C-suite execs) need to surface.
    Without this, the matcher is blind to roughly the most-fit slice
    of the senior trustee market.

Page structure (discovered via the saved fixture in
    `outputs/exec_search_html_samples/odgers_board.html`):

The opportunities-board domain renders the listings server-side as a
single `<table id="opboard_list">` on one page (no pagination needed
for the volumes we see). Each role is a `<tr class="clickable-row">`
with five `<td>` cells in this fixed order:

    [0] Opportunity title — typically "ROLE — ORGANISATION" or
                            "ROLE, ORGANISATION" (sometimes ", and"
                            in oddly-named roles, handle both).
    [1] Location           e.g. "UK - Southeast England" or "UK"
                            or "UK, UK - Northern England" (multi).
    [2] Reference          internal Odgers ID like "ASN-95624".
    [3] Handled by         always "Odgers" or a sub-brand.
    [4] Last updated       ISO-ish "2026-05-04 21:50:48".

The detail-page URL lives in the row's onclick handler rather than an
`<a href>`:
    onclick="odg_page('/Roles/Role/<slug>/<id>/');"

The opportunities board lists ALL roles Odgers is handling — most are
paid C-suite hires (CEO, CFO, etc.) which are NOT relevant to the
trustee matcher. We filter to trustee-shaped titles only via the
shared regex pattern (chair / trustee / NED / governor / etc.). The
same filter caught Goodenough College's "President and Chair of the
Board of Trustees", Royal Holloway's "Chair of Council", and so on
in the validation fixture.

Output is `outputs/odgers_trustee_roles.csv`, picked up automatically
by `match_advertised.py`'s `INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/odgers_scraper.py

Fixture-based parsing (no live fetch) for tests:
    python backend/app/matcher/odgers_scraper.py --fixture outputs/exec_search_html_samples/odgers_board.html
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

ODGERS_BASE = "https://opportunities-board.odgersberndtson.com"

# Listings URL with the UK-and-Odgers-Search filter pre-applied. The
# board supports international searches too, but for Step on Board
# candidates we want UK-anchored roles only — saves processing irrelevant
# rows further down the pipeline.
LISTINGS_URL = (
    f"{ODGERS_BASE}/?o_country=UK&o_brand=Odgers+Search"
)

OUTPUT_PATH = Path("outputs/odgers_trustee_roles.csv")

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
    "reference",
]


# Trustee-shaped title regex. Same vocabulary as the artsjobs
# filter (kept deliberately consistent — a future refactor could
# centralise this in scraper_utils, but for now the duplication
# is honest about where each scraper makes its own decisions).
_TRUSTEE_SHAPED_TITLE_RE = re.compile(
    r"\b("
    r"trustee|trustees|"
    r"chair|chairperson|chairs|"
    r"board\s+member|board\s+director|board\s+governor|board\s+governors|"
    r"non[\s-]?executive|non[\s-]?exec|ned|"
    r"governance|governor|governors|"
    r"council\s+member|"
    r"committee\s+member|"
    r"treasurer|"
    r"audit\s+(?:committee\s+)?members?|"
    r"co[\s-]?opted\s+(?:trustees?|members?|directors?)"
    r")\b",
    re.IGNORECASE,
)


# Pulled from the row's onclick handler. Looks like:
#     odg_page('/Roles/Role/some-slug/415607/')
# The single quotes are guaranteed by the live page; double quotes
# would also be valid HTML but we haven't observed them.
_ONCLICK_URL_RE = re.compile(
    r"""odg_page\(\s*['"]([^'"]+)['"]\s*\)""",
    re.IGNORECASE,
)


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
    reference: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    """True if the role title looks like a trustee/board/chair role.

    Used as the primary filter — Odgers' opportunities board lists
    every role they're recruiting for, including paid C-suite hires
    that are completely irrelevant to Step on Board candidates. Without
    this filter, the scraper output would be ~95% noise.
    """
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _split_title_and_org(combined: str) -> tuple[str, Optional[str]]:
    """Odgers writes role titles as "ROLE — ORGANISATION" using
    a variety of separators (em-dash, en-dash, hyphen with spaces,
    or comma). Try each in order; if none match, return the whole
    string as the title and None as the organisation.

    Examples we want to handle:
        "Chair – The Royal College of Music"
            → ("Chair", "The Royal College of Music")
        "Independent Trustees, University of Bristol"
            → ("Independent Trustees", "University of Bristol")
        "Customer & Transformation NED (and Chair of the Customer
            Committee) - Cottsway"
            → ("Customer & Transformation NED (and Chair of the
                Customer Committee)", "Cottsway")
        "President and Chair of the Board of Trustees, Goodenough
            College - UK"
            → ("President and Chair of the Board of Trustees",
                "Goodenough College")  (split on first comma; the
                trailing " - UK" is then stripped from the org)

    Returning ("", None) on empty input keeps the caller's logic
    simple — they just check for None on the org side.
    """
    if not combined:
        return ("", None)

    # Order matters: em-dash and en-dash before plain hyphen so
    # "President and Chair of the Board of Trustees, Goodenough
    # College - UK" splits at the comma first, not the trailing
    # " - UK".
    for sep in [" – ", " — ", ", ", " - "]:
        if sep in combined:
            head, _, tail = combined.partition(sep)
            head = head.strip()
            tail = tail.strip()
            # Trim trailing " - UK" / ", UK" noise that some titles add
            # AFTER the org name. Caller then sees a clean org.
            tail = re.sub(r"\s*[-–,]\s*UK$", "", tail)
            return (head, tail or None)

    return (combined.strip(), None)


def parse_row(tr: Tag) -> Optional[Role]:
    """Parse one `<tr class="clickable-row">` into a Role.

    Returns None for rows that don't have at least a title cell — those
    are safer to drop than to emit half-formed.
    """
    cells = tr.find_all("td")
    if len(cells) < 5:
        return None

    role = Role()

    title_text = clean_text(cells[0].get_text(" ", strip=True))
    if not title_text:
        return None
    title, org = _split_title_and_org(title_text)
    role.role_title = title
    role.charity_name = org

    role.location = clean_text(cells[1].get_text(" ", strip=True))
    role.reference = clean_text(cells[2].get_text(" ", strip=True))

    onclick = tr.get("onclick") or ""
    match = _ONCLICK_URL_RE.search(onclick)
    if match:
        role.role_url = abs_url(match.group(1), ODGERS_BASE)

    return role


def parse_html(html: str) -> list[Role]:
    """Parse the listings table from a saved or freshly-fetched HTML
    string. Exposed separately from `scrape_listings_page` so tests
    can drive parsing off a stable fixture without mocking the
    HTTP layer.
    """
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id="opboard_list")
    if not table:
        return []
    rows = table.find_all("tr", class_="clickable-row")
    parsed = [parse_row(tr) for tr in rows]
    return [r for r in parsed if r is not None]


def scrape_listings_page() -> list[Role]:
    """Fetch + parse the Odgers UK board. The board is a single page
    so no pagination loop is needed — once that changes (or if Odgers
    adds a country switcher we want to walk), promote this to a
    page-by-page generator like the other scrapers.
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
    """Write the kept roles to `outputs/odgers_trustee_roles.csv`.
    Same column shape as the other source CSVs (artsjobs / reach /
    ncvo / thirdsector) so `match_advertised.py`'s combined-load
    works without special-casing.
    """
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
                "source": "odgers",
                "scraped_at": timestamp,
                "salary": r.salary,
                "reference": r.reference,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixture",
        type=Path,
        default=None,
        help=(
            "Parse a saved HTML fixture instead of fetching live. "
            "Useful for offline testing / re-running the parser "
            "against a known input."
        ),
    )
    args = parser.parse_args()

    if args.fixture:
        if not args.fixture.exists():
            raise SystemExit(f"Fixture not found: {args.fixture}")
        with args.fixture.open(encoding="utf-8") as fh:
            html = fh.read()
        all_roles = parse_html(html)
        kept = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
        print(f"Parsed {len(all_roles)} rows from fixture; "
              f"{len(kept)} trustee-shaped.")
    else:
        kept = scrape_all()

    write_csv(kept)


if __name__ == "__main__":
    main()
