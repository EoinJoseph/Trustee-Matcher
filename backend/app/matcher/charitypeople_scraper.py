"""
Scrape trustee / chair / NED / board roles from Charity People's
jobs page (https://www.charitypeople.co.uk/jobs).

Why this scraper exists:
    Charity People is a long-running UK charity-sector recruitment
    consultancy. Their jobs page is a WP Job Manager (WordPress)
    archive of every role they've posted — typically 150-200
    listings at any moment, the bulk of which are PAID hires
    (fundraising, CEO, ops). Trustee/chair roles are a small
    fraction — usually fewer than 5 currently-open.

    Trustee volume is low (often 0 currently-open trustee-shape
    roles, with 15-25 historic filled placements visible on the
    page). But the value of having this source isn't current-day
    volume — it's tomorrow's. When a trustee opens up at Charity
    People, we want it captured automatically, not three days
    after the researcher manually finds it.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/charity_people.html`):

WP Job Manager renders each role as:

    <li class="post-NNNN job_listing type-job_listing status-publish
              job-type-part-time job-type-volunteer
              [job_position_filled]">
      <a href="https://charitypeople.co.uk/job/<slug>-NNNN/">
        <img class="company_logo" />
        <div class="position">
          <h3>ROLE TITLE</h3>
          <div class="company">
            <span class="tagline">Charity People</span>
          </div>
        </div>
        <div class="location">LOCATION</div>
        <ul class="meta">
          <li class="job-type part-time">Part Time</li>
          <li class="job-type volunteer">Volunteer</li>
          <li class="date"><time datetime="YYYY-MM-DD">Posted X ago</time></li>
          <li>Salary/notes</li>
        </ul>
      </a>
    </li>

Crucial filter: the `job_position_filled` class indicates a role
that's been placed/closed. We skip these — historic placements
aren't useful to a researcher building today's shortlist.

The `.tagline` is always "Charity People" (the recruiter, not the
hiring charity). The actual charity name is on the detail page
only; charity_name in our CSV is left None for this source. The
semantic ranker reads the description page for top candidates.

Pagination is AJAX-driven (`href="#"`) — page 1 is what the static
HTML gives us. At ~150 listings/page and trustee-shape being a
tiny fraction, page 1 covers it.

Output is `outputs/charitypeople_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/charitypeople_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/charitypeople_scraper.py \\
        --fixture outputs/exec_search_html_samples/charity_people.html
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

CHARITYPEOPLE_BASE = "https://www.charitypeople.co.uk"
LISTINGS_URL = f"{CHARITYPEOPLE_BASE}/jobs"

# Charity People sits behind Cloudflare ("cloudflare" + "captcha"
# both appear in the rendered HTML). The default
# TrusteesUnlimitedMatcher/0.1 UA gets through today, but
# Cloudflare's bot heuristics can flip without warning. Pre-empt
# that by sending a browser UA the same way Saxton Bampfylde and
# Guardian Jobs already do — small defensive change, no behaviour
# difference when not under bot protection. (Added 27 May 2026
# after the production "scrapers returning 0" investigation found
# this was one of the four sites flagged.)
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/charitypeople_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/charitypeople_response_dump.html"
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

# Charity People's listings include paid hires (fundraising,
# CEO, ops, etc.). We MUST filter to trustee-shape titles —
# this is a strict filter, not a soft warn-on-miss like the
# already-curated exec-search firms.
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
    location: Optional[str] = None
    time_commitment: Optional[str] = None
    posted_date: Optional[str] = None
    salary: Optional[str] = None
    filled: bool = False


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<li class="job_listing">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    classes = card.get("class", [])
    role.filled = "job_position_filled" in classes

    link = card.find("a", href=True)
    if link:
        role.role_url = abs_url(link.get("href"), CHARITYPEOPLE_BASE)

    h3 = card.find("h3")
    if h3:
        role.role_title = clean_text(h3.get_text(" ", strip=True)) or None

    loc = card.find(class_="location")
    if loc:
        role.location = clean_text(loc.get_text(" ", strip=True)) or None

    # Job type chips (Part Time / Full Time / Volunteer / etc.)
    # — concat into a single time_commitment string.
    chips = []
    for chip in card.find_all("li", class_=lambda c: bool(c) and "job-type" in c):
        chips.append(clean_text(chip.get_text(" ", strip=True)))
    if chips:
        role.time_commitment = ", ".join(chips)

    # Posted date — the <time datetime="YYYY-MM-DD"> attribute is
    # the authoritative form. The visible text is "Posted X ago".
    date_li = card.find("li", class_="date")
    if date_li:
        time_tag = date_li.find("time")
        if time_tag and time_tag.get("datetime"):
            role.posted_date = time_tag.get("datetime")

    # Last <li> in the meta block tends to be a salary/notes line
    # ("Reasonable expenses covered", "£35,000-£40,000", etc.)
    meta_ul = card.find("ul", class_="meta")
    if meta_ul:
        items = meta_ul.find_all("li")
        if items:
            last_text = clean_text(items[-1].get_text(" ", strip=True))
            # Heuristic: if the last li is NOT a job-type / date,
            # treat it as salary notes. Avoids capturing the
            # "Posted X ago" text as salary.
            last_classes = items[-1].get("class", [])
            if not any(c in ("date", "job-type") or "job-type" in c
                       for c in last_classes):
                if last_text:
                    role.salary = last_text

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all role cards from the listings page. Returns
    EVERY card (filled + open + non-trustee-shape) — the caller
    is responsible for the filters.
    """
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("li", class_="job_listing")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/charitypeople_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                # Charity People's listing cards show the
                # RECRUITER (Charity People) in .tagline, not the
                # hiring charity. The actual charity is on the
                # detail page — left None here.
                "charity_name": None,
                "location": r.location,
                "time_commitment": r.time_commitment,
                # `posted_date` is post-date, not closing date.
                # Closing date lives on the detail page only.
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "charitypeople",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=0 cards
        2 — live fetch failed
        3 — live fetch returned 200 but parsed 0 cards
            (NB: 0 trustee-shape open roles is NOT exit 3 — the
            page parsed fine, there just aren't currently any
            trustee roles open at Charity People. We exit 0 with
            an empty CSV so the global refresh doesn't treat that
            as a scraper failure.)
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
        open_trustees = [
            r for r in all_roles
            if not r.filled and _is_trustee_shaped(r.role_title)
        ]
        filled_trustees = sum(
            1 for r in all_roles
            if r.filled and _is_trustee_shaped(r.role_title)
        )
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(open_trustees)} open trustee-shape, "
              f"{filled_trustees} filled trustee-shape (historic).")
        write_csv(open_trustees)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL, user_agent=_BROWSER_UA)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_marker = "job_listing" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains job_listing class: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    all_roles = parse_html(html)
    open_trustees = [
        r for r in all_roles
        if not r.filled and _is_trustee_shaped(r.role_title)
    ]
    filled_trustees = sum(
        1 for r in all_roles
        if r.filled and _is_trustee_shaped(r.role_title)
    )
    open_count = sum(1 for r in all_roles if not r.filled)
    print(f"\nLive fetch: {len(all_roles)} total cards; "
          f"{open_count} open, {len(all_roles) - open_count} filled. "
          f"Open trustee-shape: {len(open_trustees)} "
          f"(plus {filled_trustees} filled trustee historics).")

    if len(all_roles) == 0:
        print("    Page parsed 0 cards - this is a scraper failure "
              "(structure changed); keeping previous CSV in place.")
        return 3

    # Always write (even if empty) — current snapshot might have
    # zero open trustee roles and that's fine. The empty CSV is
    # the truth.
    write_csv(open_trustees)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
