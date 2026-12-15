"""
Scrape trustee / chair / NED / board roles from Russam's roles archive.

Why this scraper exists:
    Russam is a UK exec-search consultancy. Their public roles
    archive at https://russam.co.uk/roles/ lists ALL current
    mandates — typically 10-20 across paid interim CEOs, fractional
    CFOs, exec hires, AND trustee/board appointments. Their own
    taxonomy tags each card with the role type via a CSS class
    (`b-card__trustee` for trustee roles, others for paid hires).

    Volume is low — typically 1-3 trustee roles on the page at any
    given time. Worth scraping because Russam's trustee placements
    are senior (chair of NHS trusts, charity finance committees,
    board director appointments) and rarely appear on the volunteer
    boards we already scrape.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/russam_roles.html`):

WordPress with BEM class naming. Each role is an `<article>`:

    <article class="b-card b-card--role">
      <div class="b-card__main">
        <div class="b-card__tag b-card__trustee">Trustee</div>
        <div class="b-card__title"><h4>ROLE TITLE</h4></div>
        <div class="b-card__location">Hybrid</div>
        <div class="b-card__prose">Voluntary</div>
        <div class="b-card__ref"><span>Ref</span>10496</div>
        <div class="b-card__more">
          <a href="https://russam.co.uk/roles/<slug>/">Apply for this job</a>
        </div>
      </div>
    </article>

The `b-card__trustee` class on the tag div is Russam's own
trustee/board categorisation. We filter to that specifically —
keeps us aligned with their own labelling and avoids false
positives on paid CFO/COO/CEO roles that happen to mention
"board" in the description.

Output is `outputs/russam_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/russam_scraper.py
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

RUSSAM_BASE = "https://russam.co.uk"
LISTINGS_URL = f"{RUSSAM_BASE}/roles/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/russam_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/russam_response_dump.html"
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
    location: Optional[str] = None
    salary: Optional[str] = None
    reference: Optional[str] = None


def _value_after_icon(tag: Optional[Tag]) -> Optional[str]:
    """Many of Russam's fields render an `<i class="fa">` icon
    followed by the value text in the same div. Strip the icon
    before reading.
    """
    if tag is None:
        return None
    for icon in list(tag.find_all("i")):
        icon.extract()
    text = clean_text(tag.get_text(" ", strip=True))
    return text or None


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

    role.location = _value_after_icon(card.find(class_="b-card__location"))
    role.salary = _value_after_icon(card.find(class_="b-card__prose"))

    ref_div = card.find(class_="b-card__ref")
    if ref_div:
        # Strip the "Ref" label
        text = clean_text(ref_div.get_text(" ", strip=True))
        m = re.match(r"^\s*Ref\s+(.+)$", text, re.IGNORECASE)
        role.reference = m.group(1) if m else text or None

    more_div = card.find(class_="b-card__more")
    if more_div:
        link = more_div.find("a", href=True)
        if link:
            role.role_url = abs_url(link.get("href"), RUSSAM_BASE)

    if not role.role_title and not role.role_url:
        return None
    return role


def _is_trustee_card(card: Tag) -> bool:
    """Russam's own categorisation: cards with the `b-card__trustee`
    class on their tag div are trustee/board roles. This is more
    reliable than a title regex.
    """
    tag_div = card.find(class_="b-card__tag")
    if tag_div is None:
        return False
    classes = tag_div.get("class", [])
    return "b-card__trustee" in classes


def parse_html(html: str) -> tuple[list[Role], int]:
    """Parse all `.b-card.b-card--role` articles. Returns
    (trustee_roles_only, total_cards_seen).
    """
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("article", class_="b-card")
    trustee_roles: list[Role] = []
    for c in cards:
        if not _is_trustee_card(c):
            continue
        parsed = parse_card(c)
        if parsed is not None:
            trustee_roles.append(parsed)
    return trustee_roles, len(cards)


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/russam_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                # Russam's role title typically includes the
                # charity name as the prefix ("United Bible
                # Societies Association - Chair of the Finance &
                # Audit Committee"). We leave charity_name None
                # and let the semantic ranker parse from title.
                "charity_name": None,
                "location": r.location,
                "time_commitment": None,
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "russam",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=0 cards
        2 — live fetch failed
        3 — live fetch returned 200 but parsed 0 cards at all
            (suggests structure change, not just "no trustees")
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
        kept, total = parse_html(html)
        print(f"Parsed {total} total .b-card cards from fixture; "
              f"{len(kept)} trustee-tagged.")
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
    has_marker = "b-card--role" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains b-card--role class: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    kept, total = parse_html(html)
    print(f"\nLive fetch: {total} .b-card cards parsed; "
          f"{len(kept)} trustee-tagged.")

    if total == 0:
        print("    No cards at all - keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
