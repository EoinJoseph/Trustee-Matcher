"""
Scrape trustee / chair / NED roles from VODA's trustee vacancies page.

Why this scraper exists:
    VODA (Voluntary Organisations Development Agency) is a North
    East England voluntary-sector infrastructure body. Their
    trustee-vacancies page at
    https://voda.org.uk/support-for-trustees/trustee-vacancies/
    aggregates ALL current trustee/chair/NED openings at North
    East charities — typically 5-15 currently-open opportunities
    that would otherwise only surface on individual charity
    websites.

    Volume is moderate (~5-15 roles) but ALL geographically
    concentrated in North East England (Newcastle, Sunderland,
    Northumberland). For candidates with North East geography
    preferences, VODA is the single highest-density source for
    small/mid-charity trustee vacancies.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/voda_trustees.html`):

VODA lists each opportunity inline as a `<p>` paragraph
containing:
- A description (charity name, role context, skills wanted)
- A "Read more here" or role-title link pointing to
  `https://voda.getvolunteering.co.uk/opportunity/<slug>-<id>`

    <p>
      Lingoocial CIC is seeking 3–5 Non-Executive Directors...
      <a href="https://voda.getvolunteering.co.uk/opportunity/non-executive-director-1650">
        Read more here
      </a>
    </p>

The URL slug always encodes the role type ("trustee-various-skills",
"fundraising-committee-chair", "non-executive-director", etc).
We use the slug + paragraph description as the canonical signal,
then the semantic ranker reads the full description on the
linked detail page.

Filter: trustee-shape regex on the URL slug. Every opportunity
on this page is genuinely a trustee/board role, but the regex
acts as a defensive filter in case VODA ever expands to include
volunteer-only (non-board) listings.

Output is `outputs/voda_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/voda_scraper.py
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
from scraper_utils import clean_text
from website_scanner import _http_get

VODA_BASE = "https://voda.org.uk"
LISTINGS_URL = f"{VODA_BASE}/support-for-trustees/trustee-vacancies/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/voda_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/voda_response_dump.html"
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

_TRUSTEE_SHAPED_RE = re.compile(
    r"\b("
    r"trustees?|chairs?|chairperson|"
    r"board\s+members?|board\s+directors?|board\s+governors?|"
    r"non[\s-]?executive|non[\s-]?exec|ned|"
    r"governance|governors?|treasurer|"
    r"committee[\s-]+(chair|members?)"
    r")\b",
    re.IGNORECASE,
)

_DETAIL_URL_RE = re.compile(
    r"^https?://voda\.getvolunteering\.co\.uk/opportunity/([^/?#]+)$"
)


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    description: Optional[str] = None


def _title_from_slug_or_text(slug: str, link_text: str) -> str:
    """If the link text is generic (Read more / Find out more), derive
    the title from the URL slug by stripping the trailing ID and
    titlecasing the slug. Otherwise use the link text.
    """
    if link_text and not re.search(r"^(read|find|click|view|see)\s+(more|out)", link_text, re.IGNORECASE):
        return link_text
    # Strip trailing -NNNN id from slug, replace hyphens with spaces, titlecase
    base = re.sub(r"-\d+$", "", slug)
    return base.replace("-", " ").title()


def parse_html(html: str) -> list[Role]:
    """Parse all opportunity links from the VODA trustee-vacancies
    page. Each is a `<p>` containing a description and a link to
    voda.getvolunteering.co.uk/opportunity/<slug>-<id>.
    """
    soup = BeautifulSoup(html, "html.parser")
    roles: list[Role] = []
    seen_urls: set[str] = set()
    for link in soup.find_all("a", href=True):
        href = link.get("href", "").strip()
        m = _DETAIL_URL_RE.match(href)
        if not m:
            continue
        slug = m.group(1)
        if href in seen_urls:
            continue
        # Defensive filter: keep only trustee-shape slugs
        if not _TRUSTEE_SHAPED_RE.search(slug.replace("-", " ")):
            continue
        seen_urls.add(href)
        link_text = clean_text(link.get_text(" ", strip=True)) or ""
        title = _title_from_slug_or_text(slug, link_text)
        # Description is the parent paragraph's full text, minus
        # the link text itself.
        p = link.parent
        description: Optional[str] = None
        if p:
            full_text = clean_text(p.get_text(" ", strip=True))
            if link_text and full_text.endswith(link_text):
                description = full_text[: -len(link_text)].strip()
            else:
                description = full_text
        roles.append(Role(role_title=title, role_url=href, description=description))
    return roles


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/voda_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                # Charity name lives in the description prose, not
                # broken out as a structured field. Left None;
                # the semantic ranker reads the description.
                "charity_name": None,
                # VODA = North East England by definition.
                "location": "North East England",
                "time_commitment": None,
                "closing_date": None,
                "description": r.description,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "voda",
                "scraped_at": timestamp,
                "salary": None,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=1 card
        2 — live fetch failed
        3 — live fetch returned 200 but parsed 0 roles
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
        print(f"Parsed {len(roles)} trustee-shape opportunities from fixture.")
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
    has_marker = "voda.getvolunteering.co.uk/opportunity" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains getvolunteering opportunity links: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    roles = parse_html(html)
    print(f"\nLive fetch: {len(roles)} trustee-shape opportunities.")

    if len(roles) == 0:
        print("    No roles parsed - keeping previous CSV in place.")
        return 3

    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
