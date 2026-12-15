"""
Scrape trustee / chair / NED / board roles from UK Sport's
board-vacancies page.

Why this scraper exists:
    UK Sport is the UK government agency responsible for high-
    performance sport. They aggregate board / NED / trustee
    vacancies from their member National Governing Bodies (NGBs)
    on a single page at
    https://www.uksport.gov.uk/our-work/leadership-development-and-governance/board-vacancies.

    Volume is moderate (typically 5-15 live board appointments)
    but the value is mix: sports charities and NGBs that don't
    appear on any of our other sources. Skateboard GB, British
    Dodgeball, Yorkshire & North East Hockey, EMD UK — these
    won't surface on Reach / NCVO / Eastside because they're
    NGBs not big charities.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/uksport_boards.html`):

Server-rendered, clean `.job-search__job` cards:

    <div class="job-search__job">
      <div class="job-search__job__info">
        <p class="job-search__job__info__header">
          <a href=".../global/jobs/<org>/<date>/<slug>">
            Independent Director - Risk & Governance
          </a>
        </p>
        <p class="job-search__job__info__organization">British Dodgeball</p>
        <p class="job-search__job__info__location">United Kingdom...</p>
        <p class="job-search__job__info__closing">15 May 2026</p>
        <p class="job-search__job__info__salary">
          Voluntary, expenses reimbursed
        </p>
      </div>
      <div class="job-search__job__logo">
        <img alt="..." src="..." />
      </div>
    </div>

Filter: keep cards whose title matches the trustee-shape regex.
UK Sport's board-vacancies page is mostly board-shape already
but occasionally lists paid Operations Director or coaching
roles too (the page is just "current vacancies from member
NGBs", not strictly board-only).

Output is `outputs/uksport_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/uksport_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/uksport_scraper.py \\
        --fixture outputs/exec_search_html_samples/uksport_boards.html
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

UKSPORT_BASE = "https://www.uksport.gov.uk"
LISTINGS_URL = (
    f"{UKSPORT_BASE}"
    f"/our-work/leadership-development-and-governance/board-vacancies"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/uksport_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/uksport_response_dump.html"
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

# Strict filter — UK Sport's board-vacancies page occasionally
# includes paid operations director / coaching roles. Drop those.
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
    r"independent\s+director|"  # NGBs use this for trustee-like roles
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
    closing_date: Optional[str] = None
    salary: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _info_p(card: Tag, suffix: str) -> Optional[str]:
    """Return text from a
    `<p class="job-search__job__info__<suffix>">` inside the card.
    """
    p = card.find("p", class_=lambda c: bool(c) and f"info__{suffix}" in c)
    if p is None:
        return None
    text = clean_text(p.get_text(" ", strip=True))
    return text or None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="job-search__job">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    header = card.find(
        "p",
        class_=lambda c: bool(c) and "info__header" in c,
    )
    if header:
        link = header.find("a", href=True)
        if link:
            role.role_url = abs_url(link.get("href"), UKSPORT_BASE)
            role.role_title = clean_text(link.get_text(" ", strip=True)) or None

    role.charity_name = _info_p(card, "organization")
    role.location = _info_p(card, "location")
    role.closing_date = _info_p(card, "closing")
    role.salary = _info_p(card, "salary")

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all `.job-search__job` cards from the listings page."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("div", class_="job-search__job")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/uksport_trustee_roles.csv."""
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
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "uksport",
                "scraped_at": timestamp,
                "salary": r.salary,
                # UK Sport always = Sport sector.
                "sector": "Sport / Governance",
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=0 trustee cards
        2 — live fetch failed
        3 — live fetch returned 200 but parsed 0 cards at all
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
        kept = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
        dropped = len(all_roles) - len(kept)
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(kept)} trustee-shape, {dropped} dropped (paid).")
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
    has_marker = "job-search__job" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains job-search__job class: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    all_roles = parse_html(html)
    kept = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
    dropped = len(all_roles) - len(kept)
    print(f"\nLive fetch: {len(all_roles)} cards parsed; "
          f"{len(kept)} trustee-shape, {dropped} dropped (paid).")

    if len(all_roles) == 0:
        print("    Page parsed 0 cards - keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
