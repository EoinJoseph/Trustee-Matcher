"""
Scrape trustee / chair / NED roles from People Beyond Profit's jobs page.

Why this scraper exists:
    People Beyond Profit (peoplebeyondprofit.co.uk) is a UK
    charity-sector recruitment firm. Their /jobs/ page is a
    Squarespace blog archive of every live mandate — mostly
    paid charity-sector hires (CEO, Director of Fundraising,
    etc.), with occasional trustee/chair appointments mixed in.

    Volume is small (typically 1-3 trustee/chair-shape roles
    among ~20 total live mandates). Strict trustee-shape filter
    applied via title regex.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/pbp_jobs.html`):

PBP uses Squarespace's "blog basic grid" layout. Each role is
an `<article class="blog-basic-grid--container">` with:

    <article class="blog-basic-grid--container">
      <a class="image-wrapper" href="/jobs/<slug>">
        <img class="image" />
      </a>
      <div class="blog-basic-grid--text">
        <h1>Chair of Trustees</h1>
        <h3>Chair The Foundation for Common Land</h3>
        <span class="excerpt">...</span>
      </div>
    </article>

Output is `outputs/pbp_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/pbp_scraper.py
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

PBP_BASE = "https://peoplebeyondprofit.co.uk"
LISTINGS_URL = f"{PBP_BASE}/jobs/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/pbp_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/pbp_response_dump.html"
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
    subtitle: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one Squarespace blog grid article into a Role."""
    role = Role()

    h1 = card.find("h1")
    if h1:
        role.role_title = clean_text(h1.get_text(" ", strip=True)) or None
    h3 = card.find("h3")
    if h3:
        role.subtitle = clean_text(h3.get_text(" ", strip=True)) or None

    img_link = card.find("a", class_="image-wrapper")
    if img_link:
        href = img_link.get("href", "").strip()
        if href:
            role.role_url = abs_url(href, PBP_BASE)

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all .blog-basic-grid--container articles."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("article", class_="blog-basic-grid--container")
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
                # The h3 subtitle often encodes the charity name
                # ("Chair The Foundation for Common Land"). Pass
                # it through as description so the semantic ranker
                # can extract the charity name from prose.
                "charity_name": None,
                "location": None,
                "time_commitment": None,
                "closing_date": None,
                "description": r.subtitle,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "pbp",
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
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_marker = "blog-basic-grid--container" in html
    print(f"    HTTP {status}, {len(html):,} bytes")
    print(f"    contains blog-basic-grid--container: {has_marker}")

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
