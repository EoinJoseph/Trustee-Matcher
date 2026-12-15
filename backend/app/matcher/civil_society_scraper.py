"""
Scrape trustee / chair / NED roles from Civil Society Jobs
(jobs.civilsociety.co.uk).

Why this scraper exists:
    Civil Society is a UK third-sector news + jobs platform.
    Their jobs subdomain hosts charity-sector vacancies including
    a trustee / board section. Investigated and deferred earlier
    in M2 phase 4 as an SPA — now revived with Playwright support.

    Volume estimate based on the live site: typically 5-20
    trustee-shape roles across the board / NED / trustee
    categories.

    THIS IS AN SPA. Static HTML at jobs.civilsociety.co.uk is a
    layout shell only; cards load via JS. We use Playwright via
    the shared `playwright_fetcher.fetch_rendered_html` helper.

⚠️ SELECTORS NEED VERIFICATION ⚠️

    Written without local Playwright access. See
    `mynewterm_scraper.py`'s top-of-file verification protocol.
    Civil Society Jobs' DNS didn't resolve in the Cowork sandbox
    so the rendered structure is best-guess only.

Output is `outputs/civil_society_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/civil_society_scraper.py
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

# NOTE 14 May 2026: `jobs.civilsociety.co.uk` returns DNS NXDOMAIN —
# the subdomain has been discontinued. The main www.civilsociety.co.uk
# /jobs/ page returns a layout shell with no job listings (Civil
# Society is now a charity-sector news / training / governance
# publication, not a jobs board).
#
# The scraper points at the main /jobs/ URL so it can be revived
# without a code change if Civil Society ever restores a jobs
# board. In the meantime, expect exit code 3 (parsed 0 cards) and
# the orchestrator preserves an empty CSV.
CS_BASE = "https://www.civilsociety.co.uk"
LISTINGS_URL = f"{CS_BASE}/jobs/"

# Wide net of wait selectors — Civil Society's exact CMS isn't
# known.
_WAIT_FOR_SELECTOR = (
    ".job-listing, .job-card, [class*='job-result'], "
    ".vacancy-item, article.job, .search-result"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/civil_society_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/civil_society_response_dump.html"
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


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _first_match_text(card: Tag, selectors: list[str]) -> Optional[str]:
    for sel in selectors:
        el = card.select_one(sel)
        if el is not None:
            text = clean_text(el.get_text(" ", strip=True))
            if text:
                return text
    return None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one Civil Society Jobs role card. Defensive selectors
    until structure is verified.
    """
    role = Role()

    title_link = card.select_one(
        "h2 a, h3 a, .job-title a, .vacancy-title a, a.job-link, "
        ".result-title a"
    )
    if title_link:
        href = title_link.get("href", "").strip()
        if href:
            role.role_url = abs_url(href, CS_BASE)
        span = title_link.find("span")
        if span:
            role.role_title = clean_text(span.get_text(" ", strip=True)) or None
        else:
            role.role_title = clean_text(title_link.get_text(" ", strip=True)) or None

    role.location = _first_match_text(
        card,
        [
            ".location",
            ".job-location",
            ".vacancy-location",
            "[class*='location']",
        ],
    )

    role.salary = _first_match_text(
        card,
        [
            ".salary",
            ".job-salary",
            ".vacancy-salary",
            "[class*='salary']",
        ],
    )

    role.charity_name = _first_match_text(
        card,
        [
            ".recruiter",
            ".employer",
            ".company-name",
            ".organisation",
            "[class*='recruiter']",
        ],
    )

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all role cards from rendered Civil Society Jobs HTML."""
    soup = BeautifulSoup(html, "html.parser")
    cards: list[Tag] = []
    for selector in [
        ".job-listing",
        ".job-card",
        "article.job",
        ".vacancy-item",
        "[class*='job-result']",
        ".search-result",
        "li.search-result",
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
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "civil_society",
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
