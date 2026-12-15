"""
Scrape trustee / chair / NED roles from The Times Appointments
(appointments.thetimes.com).

Why this scraper exists:
    The Times Appointments is the senior-appointments job board
    attached to The Times newspaper, covering board / NED /
    trustee / executive roles. It's a paid platform for charity
    and corporate listings — meaning the postings tend to be
    senior and well-resourced (chair of NHS trusts, large-charity
    board chairs, etc.).

    Volume is moderate (typically 10-30 live trustee-shape
    roles at any moment).

    THIS IS AN SPA. The static HTML at /jobs/?keywords=trustee
    contains no role data; cards are rendered client-side via
    JavaScript. We use Playwright via the shared
    `playwright_fetcher.fetch_rendered_html` helper.

    The underlying platform appears to be Madgex Globalpoint (same
    as Guardian Jobs and Charity Job Finder), so once rendered the
    structure should be `.lister__item` cards. The selectors below
    assume Madgex structure with fallbacks.

⚠️ SELECTORS NEED VERIFICATION ⚠️

    This scraper was written without being able to run Playwright
    locally. See top-of-file in `mynewterm_scraper.py` for the
    verification protocol; the same applies here.

Output is `outputs/times_appointments_trustee_roles.csv`, picked
up automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/times_appointments_scraper.py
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
from playwright_fetcher import (
    PlaywrightUnavailable,
    fetch_rendered_html,
)
from scraper_utils import abs_url, clean_text

TIMES_BASE = "https://appointments.thetimes.com"
LISTINGS_URL = f"{TIMES_BASE}/jobs/?keywords=trustee"

# CSS selector to wait for. Madgex platform pattern; fallback
# selectors handle a non-Madgex structure if Times migrates.
_WAIT_FOR_SELECTOR = ".lister__item, .job-listing, .vacancy-item, [class*='job-result']"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/times_appointments_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/times_appointments_response_dump.html"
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
    charity_name: Optional[str] = None
    location: Optional[str] = None
    salary: Optional[str] = None
    description: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _first_match_text(card: Tag, selectors: list[str]) -> Optional[str]:
    """First non-empty text match across a list of fallback selectors."""
    for sel in selectors:
        el = card.select_one(sel)
        if el is not None:
            text = clean_text(el.get_text(" ", strip=True))
            if text:
                return text
    return None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one Times Appointments role card.

    Assumes Madgex Globalpoint structure (same as Guardian) with
    fallback selectors for other CMS shapes.
    """
    role = Role()

    # Title — Madgex uses h3.lister__header > a > span. Fallbacks
    # cover plain h2/h3 anchor patterns.
    title_link = card.select_one(
        "h3.lister__header a, h2 a, h3 a, .job-title a, .vacancy-title a, a.job-link"
    )
    if title_link:
        href = title_link.get("href", "").strip()
        if href:
            role.role_url = abs_url(href, TIMES_BASE)
        span = title_link.find("span")
        if span:
            role.role_title = clean_text(span.get_text(" ", strip=True)) or None
        else:
            role.role_title = clean_text(title_link.get_text(" ", strip=True)) or None

    role.location = _first_match_text(
        card,
        [
            "li.lister__meta-item--location",
            ".job-location",
            ".vacancy-location",
            "[class*='location']",
        ],
    )

    role.salary = _first_match_text(
        card,
        [
            "li.lister__meta-item--salary",
            ".salary",
            ".job-salary",
            "[class*='salary']",
        ],
    )

    role.charity_name = _first_match_text(
        card,
        [
            "li.lister__meta-item--recruiter",
            ".recruiter",
            ".company-name",
            ".employer",
            "[class*='recruiter']",
        ],
    )

    desc = card.select_one(
        "p.lister__description, .description, .job-description, .vacancy-summary"
    )
    if desc:
        role.description = clean_text(desc.get_text(" ", strip=True)) or None

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all role cards from rendered Times Appointments HTML."""
    soup = BeautifulSoup(html, "html.parser")
    cards: list[Tag] = []
    for selector in [
        "li.lister__item",
        ".job-listing",
        ".vacancy-item",
        "[class*='job-result']",
        "article.job",
    ]:
        matches = soup.select(selector)
        if matches:
            cards = matches
            break
    parsed = [parse_card(c) for c in cards]
    seen: set[str] = set()
    deduped: list[Role] = []
    for r in parsed:
        if r is None:
            continue
        key = r.role_url or (r.role_title or "")
        if key in seen:
            continue
        seen.add(key)
        deduped.append(r)
    return deduped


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
                "time_commitment": None,
                "closing_date": None,
                "description": r.description,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "times_appointments",
                "scraped_at": timestamp,
                "salary": r.salary,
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
        roles = parse_html(html)
        warned = sum(1 for r in roles if not _is_trustee_shaped(r.role_title))
        print(f"Parsed {len(roles)} cards from fixture; "
              f"{warned} title(s) not matching trustee-shape regex.")
        write_csv(roles)
        return 0

    print(f"  fetching {LISTINGS_URL} via Playwright")
    try:
        html, error = fetch_rendered_html(
            LISTINGS_URL,
            wait_for_selector=_WAIT_FOR_SELECTOR,
        )
    except PlaywrightUnavailable as exc:
        print(f"    ERROR: {exc}")
        return 2

    if error or not html:
        print(f"    ERROR: {error}")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    print(f"    rendered {len(html):,} bytes, saved to {_RESPONSE_DUMP_PATH}")

    roles = parse_html(html)
    warned = sum(1 for r in roles if not _is_trustee_shaped(r.role_title))
    print(f"\nLive fetch: {len(roles)} card(s); "
          f"{warned} title(s) not matching trustee-shape regex.")

    if len(roles) == 0:
        print("    No cards parsed - check response dump and verify "
              "selectors. Keeping previous CSV in place.")
        return 3

    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
