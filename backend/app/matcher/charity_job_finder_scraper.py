"""
Scrape trustee / chair / NED / board roles from Charity Job Finder's
trustee category page.

Why this scraper exists:
    Charity Job Finder (charityjobfinder.co.uk) is a UK charity-
    sector job board built on the same Madgex Globalpoint platform
    that powers Guardian Jobs (`jobs.theguardian.com`). Their
    /jobs/trustee/ category is curated to trustee-shape vacancies
    only — similar low-noise structure.

    Volume is small (typically 3-8 live trustee roles) but the
    overlap with other sources is genuinely low because Charity
    Job Finder is a niche destination that smaller charities use
    when they want a non-Reach / non-CharityJob listing channel.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/charity_job_finder.html`):

Identical to Guardian Jobs (same Madgex platform):

    <li class="lister__item" id="item-NNNNN">
      <h3 class="lister__header">
        <a href="/job/NNNNN/<slug>/">ROLE TITLE</a>
      </h3>
      <ul class="lister__meta">
        <li class="lister__meta-item lister__meta-item--location">London</li>
        <li class="lister__meta-item lister__meta-item--salary">Voluntary</li>
        <li class="lister__meta-item lister__meta-item--recruiter">CharityName</li>
      </ul>
      <p class="lister__description">Preview...</p>
    </li>

Reuses the same parsing approach as guardian_scraper.py — the
underlying CMS structure is shared.

Output is `outputs/charity_job_finder_trustee_roles.csv`, picked
up automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/charity_job_finder_scraper.py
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

CJF_BASE = "https://www.charityjobfinder.co.uk"
LISTINGS_URL = f"{CJF_BASE}/jobs/trustee/"

# Charity Job Finder runs on Madgex Globalpoint, same platform
# as Guardian Jobs. Guardian needed a browser UA; CJF currently
# accepts the default identifier but Madgex's anti-scrape rules
# are shared across the platform and can flip per-tenant. Send
# a browser UA defensively. (Added 27 May 2026 after the
# production "scrapers returning 0" investigation flagged this
# site as one of four silent ones.)
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/charity_job_finder_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/charity_job_finder_response_dump.html"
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


def _meta_item(card: Tag, modifier: str) -> Optional[str]:
    item = card.find(
        "li",
        class_=lambda c: bool(c) and f"lister__meta-item--{modifier}" in c,
    )
    if item is None:
        return None
    return clean_text(item.get_text(" ", strip=True)) or None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<li class="lister__item">` into a Role."""
    role = Role()

    h3 = card.find("h3", class_="lister__header")
    if h3:
        link = h3.find("a", href=True)
        if link:
            href = link.get("href", "").strip()
            if href:
                role.role_url = abs_url(href, CJF_BASE)
            span = link.find("span")
            if span:
                role.role_title = clean_text(span.get_text(" ", strip=True)) or None
            else:
                role.role_title = clean_text(link.get_text(" ", strip=True)) or None

    role.location = _meta_item(card, "location")
    role.salary = _meta_item(card, "salary")
    role.charity_name = _meta_item(card, "recruiter")

    desc = card.find("p", class_="lister__description")
    if desc:
        role.description = clean_text(desc.get_text(" ", strip=True)) or None

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse `.lister__item` cards from the Charity Job Finder page."""
    soup = BeautifulSoup(html, "html.parser")
    items = soup.find_all("li", class_="lister__item")
    parsed = [parse_card(c) for c in items]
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
    """Write the kept roles to outputs/charity_job_finder_trustee_roles.csv."""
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
                "source": "charity_job_finder",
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
        print(f"Parsed {len(roles)} unique cards from fixture; "
              f"{warned} title(s) not matching trustee-shape regex.")
        write_csv(roles)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL, user_agent=_BROWSER_UA)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_marker = "lister__item" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains lister__item class: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    roles = parse_html(html)
    warned = sum(1 for r in roles if not _is_trustee_shaped(r.role_title))
    print(f"\nLive fetch: {len(roles)} unique card(s) parsed; "
          f"{warned} title(s) not matching trustee-shape regex.")

    if len(roles) == 0:
        print("    No cards parsed - keeping previous CSV in place.")
        return 3

    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
