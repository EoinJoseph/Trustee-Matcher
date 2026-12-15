"""
Scrape trustee / chair / NED / board roles from Starfish Search's
job-search page (https://starfishsearch.com/job-search/).

Why this scraper exists:
    Starfish Search is a UK exec-search consultancy with a distinct
    Board Practice. Volume is low (a handful of live board mandates)
    but the quality is high: chairs and trustees at large UK charities
    and public bodies.

Page structure (relaunched mid-November 2026 as a Next.js site; the
old `.roles-box` cards and the `checkbox[]=27` Board filter are gone,
which is why this source parsed 0 roles from 16 Nov to 1 Dec 2026):

    /job-search/?page=N lists every search, 10 per page, CURRENT
    searches first, then closed ones (`<li data-closed>`):

    <li>
      <a class="sf-role" href="/jobs/brc-trustee/">
        <span class="sf-role__title" data-cell="title">Trustee
          <span class="sf-role__org">British Red Cross</span></span>
        <span class="sf-role__sector" data-cell="sector">Board Practice</span>
        <span class="sf-role__closes" data-cell="closes">Closes 11 Dec</span>
      </a>
    </li>

We walk pages until the first closed row (or MAX_PAGES) and keep
open rows whose sector is "Board Practice" or whose title is
trustee-shaped. Fixture: `backend/tests/fixtures/starfish_2026_12.html`.

Output is `outputs/starfish_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/starfish_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/starfish_scraper.py \\
        --fixture outputs/exec_search_html_samples/starfish_board.html
"""

from __future__ import annotations

import argparse
import csv
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup
from scraper_utils import abs_url, clean_text
from website_scanner import _http_get

STARFISH_BASE = "https://starfishsearch.com"
LISTINGS_URL = f"{STARFISH_BASE}/job-search/"
MAX_PAGES = 6  # current searches come first; 16 live ones = 2 pages

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/starfish_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/starfish_response_dump.html"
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

# Soft warn-on-miss trustee-shape regex. The Board-category URL
# filter is curated by Starfish, so we don't gate on this regex —
# but a warning surfaces any future taxonomy drift.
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
    closing_date: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _closing(text: Optional[str]) -> Optional[str]:
    """"Closes 11 Dec →" → "11 Dec"; "View this role" → None."""
    if not text:
        return None
    m = re.search(r"closes\s+(.+)", text.replace("→", ""), flags=re.IGNORECASE)
    return m.group(1).strip() if m else None


def _is_board(sector: Optional[str], title: Optional[str]) -> bool:
    return bool(sector and "board" in sector.lower()) or _is_trustee_shaped(title)


def parse_rows(html: str) -> tuple[list[Role], int, bool]:
    """Parse one listings page. Returns (open board roles, rows seen,
    whether a closed row appeared, i.e. there are no more open ones)."""
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.find_all("a", class_="sf-role")
    roles: list[Role] = []
    hit_closed = False
    for a in rows:
        li = a.find_parent("li")
        if li is not None and li.has_attr("data-closed"):
            hit_closed = True
            continue
        title_el = a.find(attrs={"data-cell": "title"})
        org_el = a.find(class_="sf-role__org")
        title = None
        if title_el is not None:
            first = next((s for s in title_el.strings), "")
            title = clean_text(first) or None
        sector_el = a.find(attrs={"data-cell": "sector"})
        sector = clean_text(sector_el.get_text(" ", strip=True)) if sector_el else None
        if not _is_board(sector, title):
            continue
        closes_el = a.find(attrs={"data-cell": "closes"})
        roles.append(Role(
            role_title=title,
            role_url=abs_url(a.get("href", ""), STARFISH_BASE),
            charity_name=clean_text(org_el.get_text(" ", strip=True)) if org_el else None,
            closing_date=_closing(closes_el.get_text(" ", strip=True) if closes_el else None),
        ))
    return roles, len(rows), hit_closed


def parse_html(html: str) -> list[Role]:
    """Open board roles on one page (kept for fixture runs and tests)."""
    return parse_rows(html)[0]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/starfish_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                "charity_name": r.charity_name,
                # Starfish's listing cards expose neither location nor
                # description preview, time commitment, charity url,
                # salary, or sector. Detail page has all of them but
                # one HTTP request per scrape is the right trade.
                "location": None,
                "time_commitment": None,
                "closing_date": r.closing_date,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "starfish",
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
        roles = parse_html(html)
        warned = sum(1 for r in roles if not _is_trustee_shaped(r.role_title))
        print(f"Parsed {len(roles)} cards from fixture; "
              f"{warned} title(s) not matching trustee-shape regex "
              f"(kept on Starfish's category filter).")
        write_csv(roles)
        return 0

    roles: list[Role] = []
    seen_urls: set[str] = set()
    for page in range(1, MAX_PAGES + 1):
        url = LISTINGS_URL if page == 1 else f"{LISTINGS_URL}?page={page}"
        print(f"  fetching {url}")
        final_url, status, html, error = _http_get(url)
        if error or not html:
            print(f"    ERROR: {error}")
            if page == 1:
                print("    (keeping previous CSV in place - non-zero exit)")
                return 2
            break
        if page == 1:
            _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
            _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
        page_roles, n_rows, hit_closed = parse_rows(html)
        print(f"    HTTP {status}, {len(html):,} bytes: {n_rows} rows, {len(page_roles)} open board role(s)")
        if page == 1 and n_rows == 0:
            print("    No sf-role rows at all - the page layout changed. Keeping previous CSV.")
            return 3
        for r in page_roles:
            if r.role_url not in seen_urls:
                seen_urls.add(r.role_url)
                roles.append(r)
        if hit_closed or n_rows == 0:
            break

    # 0 open board roles is a real answer, not a failure.
    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
