"""
Scrape trustee roles from Trustees Unlimited's own current-roles page.

Why this scraper exists:
    Trustees Unlimited (TU) is the client organisation this matcher
    is built for. They place candidates into trustee roles full-time
    and maintain their own live-roles page at
    https://trustees-unlimited.co.uk/roles/.

    Volume: typically 10-20 currently-open trustee roles on the page.
    Every role here is exactly the shape the matcher exists to
    surface — TU's researchers have manually curated each one as
    trustee-relevant. **This is the highest-quality, lowest-noise
    advertised source by definition.**

    A philosophical note: scraping TU's own roles into a matcher
    that TU researchers use might feel circular. It isn't — TU
    researchers know their internal roles; the matcher's job is
    to add the OTHER roles their candidate might also fit. But
    including TU roles in the scored shortlist gives a researcher
    a single sorted list, and lets the semantic ranker compare
    TU roles head-to-head against externals. If a researcher
    wants TU roles excluded, that's a per-candidate filter — not
    a scraper decision.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/trustees_unlimited.html`):

TU uses the same `.b-card` BEM structure as their sister firm
Russam (russam_scraper.py). Each role is an `<article>`:

    <article class="b-card b-card--role">
      <div class="b-card__main">
        <div class="b-card__title"><h3>Trustee</h3></div>
        <div class="b-card__subtitle"><h4>Brigantia Learning Trust</h4></div>
        <div class="b-card__prose">Description preview...</div>
        <div class="b-card__more">
          <span>Closing date:</span>
          <time datetime="2026-07-13T23:59:59+00:00">July 13, 2026</time>
        </div>
        <div class="b-card__more">
          <a href="https://trustees-unlimited.co.uk/roles/<slug>/">View more</a>
        </div>
      </div>
      <div class="b-card__footer">
        <div class="b-card__location"><p>Sheffield/Hybrid</p></div>
        <div class="b-card__tag"><p>10497</p></div>
      </div>
    </article>

Cleaner than Russam's variant:
- charity_name is structured (`.b-card__subtitle h4`) rather than
  embedded in the title
- closing_date is a proper ISO datetime attribute
- description preview is on the card itself, not just detail page

No filter needed — TU's curation IS the filter. Every role on the
page is trustee-shape by definition.

Output is `outputs/trustees_unlimited_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/trustees_unlimited_scraper.py
"""

from __future__ import annotations

import argparse
import csv
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url, clean_text
from website_scanner import _http_get

TU_BASE = "https://trustees-unlimited.co.uk"
LISTINGS_URL = f"{TU_BASE}/roles/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/trustees_unlimited_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/trustees_unlimited_response_dump.html"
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


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None
    closing_date: Optional[str] = None
    reference: Optional[str] = None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<article class="b-card b-card--role">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    title_div = card.find(class_="b-card__title")
    if title_div:
        h = title_div.find(["h1", "h2", "h3", "h4", "h5"])
        if h:
            role.role_title = clean_text(h.get_text(" ", strip=True)) or None

    subtitle = card.find(class_="b-card__subtitle")
    if subtitle:
        h = subtitle.find(["h1", "h2", "h3", "h4", "h5"])
        if h:
            role.charity_name = clean_text(h.get_text(" ", strip=True)) or None

    prose = card.find(class_="b-card__prose")
    if prose:
        role.description = clean_text(prose.get_text(" ", strip=True)) or None

    # Closing date — TU includes an ISO datetime attribute on the
    # <time> tag. Prefer that over the human-readable text.
    for more in card.find_all(class_="b-card__more"):
        time_tag = more.find("time")
        if time_tag:
            iso = time_tag.get("datetime", "").strip()
            if iso:
                role.closing_date = iso
                break
            text = clean_text(time_tag.get_text(" ", strip=True))
            if text:
                role.closing_date = text
                break

    # Role URL: the "View more" button
    for more in card.find_all(class_="b-card__more"):
        link = more.find("a", href=True)
        if link:
            href = link.get("href", "").strip()
            if href:
                role.role_url = abs_url(href, TU_BASE)
                break

    location_div = card.find(class_="b-card__location")
    if location_div:
        p = location_div.find("p")
        if p:
            role.location = clean_text(p.get_text(" ", strip=True)) or None

    tag_div = card.find(class_="b-card__tag")
    if tag_div:
        p = tag_div.find("p")
        if p:
            role.reference = clean_text(p.get_text(" ", strip=True)) or None

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all `.b-card.b-card--role` articles from the listings
    page.
    """
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all(
        "article",
        class_=lambda c: bool(c) and "b-card--role" in c,
    )
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/trustees_unlimited_trustee_roles.csv."""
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
                "source": "trustees_unlimited",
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
        print(f"Parsed {len(roles)} role cards from fixture.")
        write_csv(roles)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_marker = "b-card--role" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains b-card--role class: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    roles = parse_html(html)
    print(f"\nLive fetch: {len(roles)} card(s) parsed.")

    if len(roles) == 0:
        print("    No cards parsed - keeping previous CSV in place.")
        return 3

    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
