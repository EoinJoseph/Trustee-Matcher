"""
Scrape trustee / chair / board roles from Inclusive Boards'
public opportunities page (https://www.inclusiveboards.co.uk/opportunities/).

Why this scraper exists:
    Inclusive Boards is a UK exec-search consultancy that
    specialises in placing diverse / under-represented candidates
    into board roles. Their opportunities page lists every current
    public mandate — typically 10-20 live trustee, chair, board
    member, and non-executive director appointments.

    Each card is an `<a class="opp-item">` anchor that wraps the
    full role tile (title, charity, optional location) and links
    out to a detail page. No filters / no pagination — they keep
    it simple.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/inclusive_boards.html`):

    <div id="opps-grid">
      <a class="opp-item" href=".../opportunity/<slug>/">
        <h3>
          Trustees
          <span class="open">open</span>
        </h3>
        <div class="opp-details">
          <div class="opp-detail">
            <img class="detail-icon" alt="Company Icon" />
            <h4>Lincs &amp; Notts Air Ambulance</h4>
          </div>
          <div class="opp-detail">   <!-- optional -->
            <img class="detail-icon" alt="Location Icon" />
            <h4>London</h4>
          </div>
        </div>
        <span class="button button-primary"><span>Read more</span></span>
      </a>
      ...more cards...
    </div>

The "open" badge inside the h3 is sometimes "closed" for cards
left up after the role closes. We filter to `open` only — closed
roles aren't useful for a researcher building today's shortlist.

Output is `outputs/inclusive_boards_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/inclusive_boards_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/inclusive_boards_scraper.py \\
        --fixture outputs/exec_search_html_samples/inclusive_boards.html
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

INCLUSIVE_BASE = "https://www.inclusiveboards.co.uk"
LISTINGS_URL = f"{INCLUSIVE_BASE}/opportunities/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/inclusive_boards_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/inclusive_boards_response_dump.html"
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

# Soft warn-on-miss trustee-shape regex. Inclusive Boards' page is
# already curated to board mandates so we don't gate on the regex —
# but a warning flags any taxonomy drift in their listings.
_TRUSTEE_SHAPED_TITLE_RE = re.compile(
    r"\b("
    r"trustees?|"
    r"chairs?|chairperson|"
    r"board\s+members?|board\s+directors?|board\s+governors?|"
    r"non[\s-]?executive|non[\s-]?exec|ned|"
    r"governance|governors?|"
    r"council\s+members?|"
    r"committee\s+members?|"
    r"member\s+of\s+council|"
    r"treasurer|"
    r"audit\s+(?:committee\s+)?members?|"
    r"co[\s-]?opted\s+(?:trustees?|members?|directors?)"
    r")\b",
    re.IGNORECASE,
)


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    location: Optional[str] = None
    status: Optional[str] = None  # "open" / "closed"


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _detail_value(card: Tag, alt_text: str) -> Optional[str]:
    """The Inclusive Boards layout uses the `<img alt="X Icon">`
    next to an `<h4>VALUE</h4>` to disambiguate company vs location
    fields. Find the icon by alt text, then return the sibling h4's
    text.
    """
    img = card.find("img", attrs={"alt": alt_text})
    if img is None:
        return None
    detail = img.parent
    if detail is None:
        return None
    h4 = detail.find("h4")
    if h4 is None:
        return None
    return clean_text(h4.get_text(" ", strip=True)) or None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<a class="opp-item">` anchor into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    href = card.get("href", "").strip()
    if href:
        role.role_url = abs_url(href, INCLUSIVE_BASE)

    h3 = card.find("h3")
    if h3:
        # h3 contains both the title text AND a status badge inside
        # a <span class="open"> (or "closed"). Pull the span out
        # first so the remaining text is the title.
        status_span = h3.find("span", class_=["open", "closed"])
        if status_span:
            role.status = clean_text(status_span.get_text(" ", strip=True))
            status_span.extract()
        role.role_title = clean_text(h3.get_text(" ", strip=True)) or None

    role.charity_name = _detail_value(card, "Company Icon")
    role.location = _detail_value(card, "Location Icon")

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse the opportunities-grid block from a saved or freshly-
    fetched HTML string. Returns one Role per `<a class="opp-item">`.
    """
    soup = BeautifulSoup(html, "html.parser")
    grid = soup.find(id="opps-grid")
    if grid is None:
        return []
    cards = grid.find_all("a", class_="opp-item")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/inclusive_boards_trustee_roles.csv."""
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
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "inclusive_boards",
                "scraped_at": timestamp,
                "salary": None,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=1 card
        2 — live fetch failed
        3 — live fetch returned 200 but parsed 0 cards
    """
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
        kept = [r for r in all_roles if (r.status or "open").lower() == "open"]
        dropped = len(all_roles) - len(kept)
        warned = sum(1 for r in kept if not _is_trustee_shaped(r.role_title))
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(kept)} open, {dropped} closed; "
              f"{warned} kept title(s) not matching trustee-shape regex.")
        write_csv(kept)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_marker = 'id="opps-grid"' in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains opps-grid id: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    all_roles = parse_html(html)
    kept = [r for r in all_roles if (r.status or "open").lower() == "open"]
    dropped = len(all_roles) - len(kept)
    warned = sum(1 for r in kept if not _is_trustee_shaped(r.role_title))
    print(f"\nLive fetch: {len(all_roles)} cards parsed; "
          f"{len(kept)} open, {dropped} closed; "
          f"{warned} open title(s) not matching trustee-shape regex.")

    if len(kept) == 0:
        print("    No open cards parsed - keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
