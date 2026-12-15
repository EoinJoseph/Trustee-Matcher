"""
Scrape trustee / chair / NED / board roles from LinkedIn's public
job-search results.

Why this scraper exists:
    LinkedIn is the single largest job platform in the UK, and
    many charities post trustee / chair / NED vacancies there
    exclusively or in addition to charity-sector job boards.
    Without LinkedIn coverage the matcher misses any role that
    isn't also cross-posted to Reach / NCVO / a recruiter site.

    Volume is significant: ~60 results per keyword query are
    visible to anonymous fetches without login. Different
    keywords return mostly-distinct result sets — running 4
    queries with cross-keyword dedup yielded ~170 unique trustee
    role URLs in the May 2026 probe.

Anonymous-fetch caveats:
    LinkedIn's public job-search returns the FIRST page of
    results to anonymous fetches (~60 cards), and pagination
    parameters (`&start=25`, `&start=50`) just return the same
    first page — anonymous users can't see beyond it.

    The workaround we use here is the same one CharityJob's
    scraper landed on: query multiple distinct keywords and
    dedup by URL. Each keyword's first page returns a different
    slice of the underlying index, so 4 keywords cover most
    open trustee-shape roles even without pagination.

    Detail pages at /jobs/view/<slug>-<id> require login to read
    the body. This scraper deliberately stops at the search
    results page; the listing card's title + company + location
    + post date is enough for the semantic ranker to score, and
    researchers click through with their own LinkedIn login when
    they're interested.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/linkedin_trustee.html`):

LinkedIn renders public job-search results with clean semantic
markup:

    <div class="base-card base-search-card job-search-card">
      <a class="base-card__full-link"
         href="https://uk.linkedin.com/jobs/view/<slug>-<id>?..."
         >
        <span class="sr-only">Trustees</span>
      </a>
      <div class="search-entity-media">
        <img alt="" class="artdeco-entity-image" />
      </div>
      <div class="base-search-card__info">
        <h3 class="base-search-card__title">Trustees</h3>
        <h4 class="base-search-card__subtitle">
          <a href="https://uk.linkedin.com/company/<slug>?...">
            ShareAction
          </a>
        </h4>
        <div class="base-search-card__metadata">
          <span class="job-search-card__location">London, England</span>
          <time class="job-search-card__listdate" datetime="2026-04-27">
            2 weeks ago
          </time>
        </div>
      </div>
    </div>

Filter: LinkedIn's keyword search returns a mix of trustee-shape
roles AND paid jobs whose description mentions trustees / boards
(e.g. "Trustee Tax Manager" is a paid role at a tax firm). We
filter by trustee-shape regex on title — strict, because the
title regex is the only reliable signal here.

Output is `outputs/linkedin_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/linkedin_scraper.py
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

LINKEDIN_BASE = "https://www.linkedin.com"

# Multi-keyword strategy: LinkedIn's anonymous search returns ~60
# results on page 1 only (pagination requires login). Different
# keywords return mostly-distinct result sets, so we run 4 queries
# and dedup by URL. This is the same pattern CharityJob's scraper
# uses for its 9 category URLs.
#
# Queries selected to cover the trustee-shape vocabulary without
# excessive overlap:
#   1. "trustee" — the canonical word, biggest single bucket
#   2. "chair of trustees" — chair roles that don't use "trustee"
#      in the title (e.g. "Board Chair", "Chair of the Board")
#   3. "non-executive director" — NED/NXD/board director roles
#      not titled "trustee"
#   4. "board member" — civic / charity / housing-association
#      board members not covered by the above
_KEYWORD_QUERIES: list[tuple[str, str]] = [
    ("trustee", "trustee"),
    ("chair-of-trustees", "chair+of+trustees"),
    ("non-executive-director", "non-executive+director"),
    ("board-member", "board+member"),
]

LOCATION = "United%20Kingdom"

# Browser-shaped UA — LinkedIn returns a stripped-down page to
# bot-shaped UAs (similar to Guardian Jobs' 403 behaviour).
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

# Light delay between keyword queries to be respectful and to
# avoid hitting LinkedIn's per-IP rate limit on anonymous
# searches.
_INTER_KEYWORD_DELAY_SEC = 1.5

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/linkedin_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/linkedin_response_dump.html"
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

# Strict trustee-shape filter. LinkedIn's keyword search returns
# mixed results (paid roles whose titles contain "trustee" /
# "board" / etc as decorative words), so this filter does real
# work — not just a soft warn-on-miss.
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
    posted_date: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _build_query_url(keyword_query: str) -> str:
    return (
        f"{LINKEDIN_BASE}/jobs/search/"
        f"?keywords={keyword_query}"
        f"&location={LOCATION}"
    )


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="base-card job-search-card">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    info = card.find(class_="base-search-card__info")

    # Title: h3.base-search-card__title
    title_h3 = (info or card).find(class_="base-search-card__title")
    if title_h3:
        role.role_title = clean_text(title_h3.get_text(" ", strip=True)) or None

    # Charity / company: h4.base-search-card__subtitle > a (text is
    # the org name).
    subtitle = (info or card).find(class_="base-search-card__subtitle")
    if subtitle:
        org_link = subtitle.find("a")
        if org_link:
            role.charity_name = clean_text(org_link.get_text(" ", strip=True)) or None
        else:
            role.charity_name = clean_text(subtitle.get_text(" ", strip=True)) or None

    # Location: span.job-search-card__location
    loc_span = card.find(class_="job-search-card__location")
    if loc_span:
        role.location = clean_text(loc_span.get_text(" ", strip=True)) or None

    # Posted date: <time datetime="YYYY-MM-DD">
    time_tag = card.find("time", class_="job-search-card__listdate")
    if time_tag:
        iso = time_tag.get("datetime", "").strip()
        role.posted_date = iso or clean_text(time_tag.get_text(" ", strip=True)) or None

    # Role URL: base-card__full-link is the absolute-positioned
    # overlay anchor that wraps the whole card. There are several
    # other anchors in the card (logo, company subtitle, "see more")
    # but the full-link is canonical.
    full_link = card.find("a", class_="base-card__full-link")
    if full_link:
        href = full_link.get("href", "").strip()
        if href:
            # Strip the tracking query string — LinkedIn's URLs
            # contain `?position=N&pageNum=0&refId=...` which are
            # ephemeral and break dedup across queries.
            role.role_url = abs_url(href.split("?")[0], LINKEDIN_BASE)

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all `.job-search-card` cards from a saved or freshly-
    fetched LinkedIn search-results HTML.
    """
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("div", class_="job-search-card")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def _fetch_keyword(query: str, label: str, seen_urls: set[str]) -> list[Role]:
    """Fetch one keyword's first page, return list of NEW roles
    (after dedup against seen_urls). Updates seen_urls in place.
    """
    url = _build_query_url(query)
    print(f"  fetching {url}")
    final_url, status, html, error = _http_get(url, user_agent=_BROWSER_UA)
    if error or not html:
        print(f"    ERROR on '{label}': {error}")
        return []
    has_marker = "job-search-card" in html
    print(f"    HTTP {status}, {len(html):,} bytes, has card class: {has_marker}")

    roles = parse_html(html)
    new_roles: list[Role] = []
    for r in roles:
        if r.role_url and r.role_url not in seen_urls:
            seen_urls.add(r.role_url)
            new_roles.append(r)
    print(f"    parsed {len(roles)} cards, {len(new_roles)} new after dedup")
    return new_roles


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/linkedin_trustee_roles.csv."""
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
                # LinkedIn's search-results card doesn't expose
                # closing date or description. posted_date is the
                # listing date, not closing — we don't use it as
                # closing_date.
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "linkedin",
                "scraped_at": timestamp,
                "salary": None,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=1 card across all queries
        2 — every live keyword fetch failed
        3 — live fetches returned 200 but parsed 0 trustee-shape cards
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
        trustee_shape = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
        dropped = len(all_roles) - len(trustee_shape)
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(trustee_shape)} trustee-shape, {dropped} dropped.")
        write_csv(trustee_shape)
        return 0

    # Multi-keyword live fetch with cross-keyword dedup
    all_roles: list[Role] = []
    seen_urls: set[str] = set()
    successful_fetches = 0
    fixture_html_to_save: Optional[str] = None

    for label, query in _KEYWORD_QUERIES:
        new_roles = _fetch_keyword(query, label, seen_urls)
        if new_roles or (label == _KEYWORD_QUERIES[0][0]):
            # Save first keyword's raw response for diagnostic /
            # fixture purposes.
            if label == _KEYWORD_QUERIES[0][0] and not fixture_html_to_save:
                # Re-fetch raw to dump (we only have the parsed roles).
                # Simpler: refetch the first query for the dump.
                _, _, raw, _ = _http_get(
                    _build_query_url(_KEYWORD_QUERIES[0][1]),
                    user_agent=_BROWSER_UA,
                )
                if raw:
                    fixture_html_to_save = raw
        if new_roles:
            successful_fetches += 1
            all_roles.extend(new_roles)
        # Polite delay between keyword queries
        time.sleep(_INTER_KEYWORD_DELAY_SEC)

    if fixture_html_to_save:
        _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
        _RESPONSE_DUMP_PATH.write_text(fixture_html_to_save, encoding="utf-8")
        print(f"\n    raw first-keyword response saved to {_RESPONSE_DUMP_PATH}")

    if successful_fetches == 0:
        print("\n    All LinkedIn keyword fetches failed - "
              "keeping previous CSV in place.")
        return 2

    trustee_shape = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
    dropped = len(all_roles) - len(trustee_shape)
    print(f"\nLive fetch (all keywords): {len(all_roles)} unique role cards; "
          f"{len(trustee_shape)} trustee-shape, {dropped} dropped (paid).")

    if len(trustee_shape) == 0:
        print("    No trustee-shape cards parsed - "
              "keeping previous CSV in place.")
        return 3

    write_csv(trustee_shape)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
