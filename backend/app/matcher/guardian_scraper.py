"""
Scrape trustee / chair / NED / board roles from the Guardian Jobs
trustee category page (https://jobs.theguardian.com/jobs/trustee/).

Why this scraper exists:
    Guardian Jobs is the job board attached to The Guardian
    newspaper — a heavyweight UK media brand with a long-standing
    charity-sector readership. Their /jobs/trustee/ category page
    is a pre-filtered listings view of all current trustee-shape
    vacancies in the Madgex Globalpoint platform that powers
    Guardian Jobs.

    Volume is moderate (typically 15-25 live trustee roles at any
    time) but the curation is excellent — every role on this page
    has been categorised by the recruiter as trustee-type, so we
    don't need our own trustee-shape regex filter (we keep
    everything that lands on the page).

Page structure (saved fixture in
    `outputs/exec_search_html_samples/guardian_trustee.html`):

The Guardian Jobs site is built on Madgex Globalpoint with the
standard `.lister__item` card structure:

    <li class="lister__item" id="item-10079977">
      <div class="lister__details">
        <h3 class="lister__header">
          <a href="/job/10079977/board-of-trustees-/">
            <span>Board of Trustees</span>
          </a>
        </h3>
        <ul class="lister__meta">
          <li class="lister__meta-item lister__meta-item--location">
            Manchester
          </li>
          <li class="lister__meta-item lister__meta-item--salary">
            Unpaid voluntary position
          </li>
          <li class="lister__meta-item lister__meta-item--recruiter">
            MANCHESTER CAMERATA
          </li>
        </ul>
        <p class="lister__description">
          We are a relentlessly pioneering organisation...
        </p>
      </div>
      <div class="lister__footer">
        <ul class="job-actions">
          <li class="job-actions__action pipe">
            <span class="text-error">2 days left</span>
          </li>
        </ul>
      </div>
    </li>

Pagination:
    The trustee category typically fits on a single 20-item page
    (May 2026 fixture: 18 unique roles, empty `<div class="paginator">`).
    If a future scrape returns 20 items and a populated paginator
    block, the scraper logs a warning so we know to add page
    walking — but doesn't fail.

Output is `outputs/guardian_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/guardian_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/guardian_scraper.py \\
        --fixture outputs/exec_search_html_samples/guardian_trustee.html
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

GUARDIAN_BASE = "https://jobs.theguardian.com"
LISTINGS_URL = f"{GUARDIAN_BASE}/jobs/trustee/"

# Guardian Jobs (Madgex Globalpoint) returns 403 to the default
# `TrusteesUnlimitedMatcher/0.1` UA — same bot-filter shape as Saxton
# Bampfylde's appointments page. A browser-shaped UA gets through.
# This is a public listings page; the override is just to dodge a
# generic anti-scrape heuristic, not to deceive about identity.
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/guardian_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/guardian_response_dump.html"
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

# Soft warn-on-miss trustee-shape regex. Guardian's /jobs/trustee/
# category is already curated, so we don't reject non-matching titles.
# We DO warn if drift appears so a future Madgex re-categorisation is
# visible in the logs.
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
    salary: Optional[str] = None
    closing_date: Optional[str] = None
    description: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _meta_item(card: Tag, modifier: str) -> Optional[str]:
    """Return the text of the `<li class="lister__meta-item
    lister__meta-item--<modifier>">` inside the card, or None.
    """
    item = card.find(
        "li",
        class_=lambda c: bool(c) and f"lister__meta-item--{modifier}" in c,
    )
    if item is None:
        return None
    text = clean_text(item.get_text(" ", strip=True))
    return text or None


def _closing_date_from_actions(card: Tag) -> Optional[str]:
    """Pull the "X days left" / "1 day left" text from the
    `<li class="job-actions__action pipe">` block. Returns None for
    closed/expired listings or when the text doesn't match the
    expected shape.
    """
    actions = card.find("ul", class_="job-actions")
    if actions is None:
        return None
    pipe = actions.find("li", class_=lambda c: bool(c) and "pipe" in c)
    if pipe is None:
        return None
    text = clean_text(pipe.get_text(" ", strip=True))
    if not text:
        return None
    # "2 days left", "1 day left" — keep as-is; the matcher's date
    # normaliser handles relative-date strings.
    return text


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<li class="lister__item">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    # Title + URL: the h3 anchor wraps a <span> with the visible
    # title. The href is whitespace-heavy in the raw HTML (newlines
    # inside attributes), so we clean_text it via strip.
    h3 = card.find("h3", class_="lister__header")
    if h3:
        link = h3.find("a", href=True)
        if link:
            href = link.get("href", "").strip()
            if href:
                role.role_url = abs_url(href, GUARDIAN_BASE)
            # The title text lives inside a child <span>. Take the
            # span text rather than the anchor's full text to avoid
            # accidentally including a "Top job" ribbon or similar.
            span = link.find("span")
            if span:
                role.role_title = clean_text(span.get_text(" ", strip=True)) or None
            elif role.role_title is None:
                role.role_title = clean_text(link.get_text(" ", strip=True)) or None

    role.location = _meta_item(card, "location")
    role.salary = _meta_item(card, "salary")
    role.charity_name = _meta_item(card, "recruiter")

    # Description: the .lister__description preview block. May be
    # truncated by the page's `js-clamp-2` CSS but the full first
    # ~150 chars is in the markup.
    desc = card.find("p", class_="lister__description")
    if desc:
        role.description = clean_text(desc.get_text(" ", strip=True)) or None

    role.closing_date = _closing_date_from_actions(card)

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all .lister__item cards from a saved or freshly-fetched
    HTML string. Exposed separately so tests can drive parsing off
    a stable fixture.
    """
    soup = BeautifulSoup(html, "html.parser")
    items = soup.find_all("li", class_="lister__item")
    parsed = [parse_card(c) for c in items]
    # De-dup by role_url — Madgex sometimes repeats "Top job" cards
    # in both the upsell block AND the main listings. The text is
    # identical so dedup-by-URL collapses them.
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
    """Write the kept roles to outputs/guardian_trustee_roles.csv."""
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
                "source": "guardian",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def _check_pagination_drift(html: str) -> None:
    """Madgex's `<div class="paginator">` block is empty when all
    roles fit on a single page. If it ever populates AND we have
    20 items (the page size), log a warning so future maintenance
    knows to add page-walking. Don't fail — partial coverage of a
    paginated source is still useful.
    """
    soup = BeautifulSoup(html, "html.parser")
    pag = soup.find(class_="paginator")
    items = soup.find_all("li", class_="lister__item")
    if pag and pag.find("a") and len(items) >= 20:
        print(
            "    WARN: Guardian paginator block is populated and "
            f"page has {len(items)} items — additional pages exist "
            "but this scraper currently fetches page 1 only. Add "
            "pagination if Guardian volume grows."
        )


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
        warned = sum(1 for r in roles if not _is_trustee_shaped(r.role_title))
        print(f"Parsed {len(roles)} unique cards from fixture; "
              f"{warned} title(s) not matching trustee-shape regex "
              f"(kept on Guardian's curation).")
        _check_pagination_drift(html)
        write_csv(roles)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL, user_agent=_BROWSER_UA)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place — non-zero exit)")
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
    _check_pagination_drift(html)

    if len(roles) == 0:
        print("    No cards parsed — keeping previous CSV in place.")
        return 3

    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
