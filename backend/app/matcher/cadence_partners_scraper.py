"""
Scrape trustee / chair / NED roles from Cadence Partners'
jobs archive page.

Why this scraper exists:
    Cadence Partners is a UK exec-search and advisory firm focused
    on equality, diversity and inclusion in leadership. They cover
    third-sector / charity / public-sector executive and board
    appointments alongside private-sector EDI work.

    Their /jobs/ archive page uses the Matador WordPress plugin
    (common for UK recruitment firms). Volume is small — typically
    5-8 live mandates total, of which 1-3 are trustee/board-shape
    (chairs, committee chairs). Strict title-regex filter applied.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/cadence_partners.html`):

    <h4 class="entry-title matador-job-title">
      <a href="https://cadencepartners.co.uk/jobs/<slug>-<id>/"
         title="Programme Producer">
        Programme Producer
      </a>
    </h4>

The Matador plugin wraps each job in an `<article>` container with
location, organisation, and job-type meta fields nearby. The h4
title link is the simplest stable selector across Matador-based
sites.

Output is `outputs/cadence_partners_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/cadence_partners_scraper.py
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

CADENCE_BASE = "https://cadencepartners.co.uk"
LISTINGS_URL = f"{CADENCE_BASE}/jobs/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/cadence_partners_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/cadence_partners_response_dump.html"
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

# Strict filter — Cadence's listings mix paid CEO/AD roles with
# trustee/committee-chair appointments. Drop the paid ones.
_TRUSTEE_SHAPED_TITLE_RE = re.compile(
    r"\b("
    r"trustees?|chairs?|chairperson|"
    r"board\s+members?|board\s+directors?|board\s+governors?|"
    r"non[\s-]?executive|non[\s-]?exec|ned|"
    r"governance|governors?|treasurer|"
    r"council\s+members?|committee\s+members?|committee\s+chairs?|"
    r"audit\s+(?:committee\s+)?members?|"
    r"co[\s-]?opted\s+(?:trustees?|members?|directors?)"
    r")\b",
    re.IGNORECASE,
)


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def parse_card(title_h: Tag) -> Optional[Role]:
    """Parse one `<h4 class="entry-title matador-job-title">` heading.

    Returns None if the heading has neither a title nor a link.
    """
    role = Role()
    link = title_h.find("a", href=True)
    if link:
        role.role_url = abs_url(link.get("href"), CADENCE_BASE)
        # Prefer the title attribute (canonical text) over the
        # anchor text (which may be wrapped/truncated).
        role.role_title = (
            clean_text(link.get("title", ""))
            or clean_text(link.get_text(" ", strip=True))
            or None
        )
    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all `.matador-job-title` headings from the Cadence
    archive page. Matador's plugin renders each role's title as an
    `<h4 class="entry-title matador-job-title">` inside the
    archive grid.
    """
    soup = BeautifulSoup(html, "html.parser")
    titles = soup.find_all("h4", class_="matador-job-title")
    parsed = [parse_card(h) for h in titles]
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
    """Write the kept roles to outputs/cadence_partners_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                # Cadence's listings don't expose charity_name at the
                # archive-page level — it lives on the detail page.
                # The title prefix usually encodes it for trustee
                # mandates (e.g. "<Org> - Committee Chair").
                "charity_name": None,
                "location": None,
                "time_commitment": None,
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "cadence_partners",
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
    has_marker = "matador-job-title" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains matador-job-title class: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    all_roles = parse_html(html)
    kept = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
    dropped = len(all_roles) - len(kept)
    print(f"\nLive fetch: {len(all_roles)} cards parsed; "
          f"{len(kept)} trustee-shape, {dropped} dropped (paid).")

    if len(all_roles) == 0:
        print("    No cards parsed - keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
