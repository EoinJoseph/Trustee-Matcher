"""
Scrape trustee / chair / NED / board roles from Oxford HR's
job-search page filtered to voluntary roles.

Why this scraper exists:
    Oxford HR is a UK-based international development /
    charity-sector exec-search consultancy. Their public job-search
    page supports a job-type filter, and `selected_jobtype=voluntary`
    pre-narrows to the trustee / board / chair / NED appointments
    we want — paid CEO roles are filtered out server-side, no
    client-side regex needed.

    Volume is moderate (typically 5-15 live voluntary board
    appointments). Strong on international NGOs / development
    charities — exactly the senior-NGO board space TU researchers
    care about for higher-end candidates.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/oxford_hr_voluntary.html`):

Oxford HR uses the "Simple Job Board" WordPress plugin which
renders each role as a `<div class="grid-item">` card:

    <div class="col-md-4 col-sm-6 grid-item">
      <div class="list-data">
        <header>
          <div class="job-info">
            <h4>
              <a href="https://oxfordhr.com/jobs/board-chair/">
                <span class="job-title">Board Chair</span>
                |
                <span class="company-name">Lively Minds</span>
              </a>
            </h4>
          </div>
          <div class="job-type">Voluntary</div>
          <div class="job-location">Europe, UK</div>
          <div class="job-date">Posted 24 hours ago</div>
          <p class="status">Status: Open</p>
          <div class="job-excerpt">Lively Minds is seeking...</div>
        </header>
      </div>
    </div>

No pagination needed at current volume — all 5-15 cards fit on
one page.

Output is `outputs/oxfordhr_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/oxfordhr_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/oxfordhr_scraper.py \\
        --fixture outputs/exec_search_html_samples/oxford_hr_voluntary.html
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

OXFORDHR_BASE = "https://oxfordhr.com"
# Voluntary filter URL — the matcher only cares about unpaid board
# roles, not paid CEO / Director hires. Oxford HR's own filter does
# the heavy lifting; no client-side title regex needed.
LISTINGS_URL = (
    f"{OXFORDHR_BASE}/job-search/"
    f"?search_keywords="
    f"&selected_category=-1"
    f"&selected_jobtype=voluntary"
    f"&selected_location=-1"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/oxfordhr_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/oxfordhr_response_dump.html"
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

# Soft warn-on-miss trustee-shape regex. The voluntary-jobtype filter
# is curated by Oxford HR; we don't gate on this regex but a warning
# surfaces taxonomy drift (e.g. if they re-classify paid coordinator
# roles as voluntary).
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
    location: Optional[str] = None
    time_commitment: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _strip_icon_text(tag: Optional[Tag]) -> Optional[str]:
    """Oxford HR meta items render an `<i class="fa fa-...">` icon
    inside the same container as the value. Strip the icon's text
    (usually empty but defensively handled) and return the clean
    value.
    """
    if tag is None:
        return None
    # Remove all <i> tags before reading the text
    for icon in list(tag.find_all("i")):
        icon.extract()
    text = clean_text(tag.get_text(" ", strip=True))
    return text or None


def _strip_status_prefix(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    return re.sub(
        r"^\s*status\s*:?\s*", "", text, flags=re.IGNORECASE
    ).strip() or None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="grid-item">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    info = card.find(class_="job-info")
    if info:
        link = info.find("a", href=True)
        if link:
            role.role_url = abs_url(link.get("href"), OXFORDHR_BASE)
        title_span = card.find("span", class_="job-title")
        if title_span:
            role.role_title = (
                clean_text(title_span.get_text(" ", strip=True)) or None
            )
        company_span = card.find("span", class_="company-name")
        if company_span:
            role.charity_name = (
                clean_text(company_span.get_text(" ", strip=True)) or None
            )

    role.time_commitment = _strip_icon_text(card.find(class_="job-type"))
    role.location = _strip_icon_text(card.find(class_="job-location"))

    status_p = card.find("p", class_="status")
    if status_p:
        role.status = _strip_status_prefix(
            clean_text(status_p.get_text(" ", strip=True))
        )

    excerpt = card.find(class_="job-excerpt")
    if excerpt:
        role.description = clean_text(excerpt.get_text(" ", strip=True)) or None

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all role cards from a saved or freshly-fetched HTML
    string. Uses the .sjb-listing wrapper to scope the search so
    sidebar / header /footer / unrelated grid-item containers
    aren't mistakenly treated as role cards.
    """
    soup = BeautifulSoup(html, "html.parser")
    listing = soup.find(class_="sjb-listing")
    if listing is None:
        return []
    cards = listing.find_all("div", class_="grid-item")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/oxfordhr_trustee_roles.csv."""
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
                "time_commitment": r.time_commitment,
                # Oxford HR's listing cards don't expose closing
                # date / salary / sector at the card level — they
                # live on the detail page. Card has enough for
                # ranker pre-filter.
                "closing_date": None,
                "description": r.description,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "oxfordhr",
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
        all_roles = parse_html(html)
        kept = [
            r for r in all_roles
            if (r.status or "open").lower() == "open"
        ]
        dropped = len(all_roles) - len(kept)
        warned = sum(1 for r in kept if not _is_trustee_shaped(r.role_title))
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(kept)} open, {dropped} non-open; "
              f"{warned} kept title(s) not matching trustee-shape regex.")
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
    has_marker = 'class="sjb-listing"' in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains sjb-listing class: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    all_roles = parse_html(html)
    kept = [r for r in all_roles if (r.status or "open").lower() == "open"]
    dropped = len(all_roles) - len(kept)
    warned = sum(1 for r in kept if not _is_trustee_shaped(r.role_title))
    print(f"\nLive fetch: {len(all_roles)} cards parsed; "
          f"{len(kept)} open, {dropped} non-open; "
          f"{warned} open title(s) not matching trustee-shape regex.")

    if len(kept) == 0:
        # The Simple Job Board plugin renders an explicit empty state
        # when the voluntary filter has no roles. That's a real "0",
        # not a broken parse: write an empty CSV so old roles stop
        # showing (they'd been stuck at 1 June 2026 until 3 Nov).
        if "no-job-listing" in html and len(all_roles) == 0:
            print("    Site shows 'No jobs found' - writing empty CSV.")
            write_csv([])
            return 0
        print("    No open cards parsed - keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
