"""
Scrape trustee / chair / NED / board roles from CharityJob's
volunteer-jobs board (https://www.charityjob.co.uk/).

Why this scraper exists:
    CharityJob is the largest UK charity job board. Small charities
    that don't pay exec search firms post their trustee vacancies
    here directly. Volume is large (1,500+ volunteer roles at any
    moment, of which 60-150 are trustee/board-shaped) and the
    long-tail charity coverage is broad — small / community
    organisations that wouldn't show up on Odgers or Peridot. This
    is our biggest "advertised-but-from-small-charities" source,
    bridging the gap between exec-search firms (senior placements
    at big organisations) and the unadvertised pipeline (no
    advertisement at all, evidence-from-website detection).

Multi-category coverage:
    CharityJob exposes "friendly" category URLs of the form
    /<role-type>-volunteer-jobs (e.g. /trustee-volunteer-jobs,
    /governor-volunteer-jobs) which are their own curated lists.
    Each category surfaces roles the others miss — page-1 diagnostic
    from 14 May 2026 found 93 unique URLs across 9 categories vs
    only 15 from /trustee-volunteer-jobs alone (i.e. the trustee-
    only filter was missing 84% of available board-shape roles on
    page 1).

    Notable examples surfaced only by non-trustee categories:
        - "Chair of Age UK Stockport Board" → only in /chair
        - "School Governor (Blaenau Gwent)" → only in /governor
        - "Non-Executive Director, Haven Products" → only in /non-executive

    We layer our own trustee-shape regex on top as defence-in-depth:
    a category list can still pull in adjacent matches like
    "Trustee Assistant" or "Director of Fundraising" which aren't
    board-level roles. The regex catches them.

    Categories scraped (see _CATEGORY_URLS below for the full list):
    trustee, chair, board, treasurer, governor, non-executive,
    board-member, chairperson, committee. /ned-volunteer-jobs was
    tested and dropped — strict subset of /non-executive with only
    4 roles. Cross-category dedup by role_url means a role appearing
    in multiple categories is emitted once.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/charityjob_trustees.html`):

    <article class="job-card-wrapper active"
             is-expired-job="false"
             is-future-job="false"
             job-id="1067147"
             ts-id="6">
      <div class="job-card">
        <div class="logo-wrapper">...</div>
        <div class="job-summary">
          <div class="job-type-wrapper">
            <div class="job-type top-job">Top job</div>
            <div class="job-type closing">Closing in 4 days</div>
          </div>
          <div class="job-title">
            <span class="hidden-xs hidden-sm">Trustee</span>
            <a class="hidden-md hidden-lg" href="...">Trustee</a>
          </div>
          <div class="organisation">MOVE Charity, Remote</div>
        </div>
        <div class="more-info">
          <div class="job-summary">
            <div class="job-summary-item">
              <i class="cj-icon icon-pound"></i>
              <span>Unpaid role, expenses paid</span>
            </div>
            <div class="posted-item">Posted 1 day ago</div>
          </div>
        </div>
      </div>
    </article>

Organisation + location are concatenated in one `<div class="organisation">`
as "Org Name, Location" — we split on the last comma to separate.
Sometimes the org name itself contains a comma (e.g. "Smith, Jones &
Co"), so splitting on the LAST comma is more reliable than the first.

Pagination via `?page=N`. Static HTML on page N has the role data
server-rendered, so we can simple-loop. Pages 2+ also show
pagination links to subsequent pages — we extract those to
discover the page count, or fall back to "loop until empty" with
a sanity cap of 20 pages (i.e. 300 roles ceiling, well above any
realistic count).

Expired-role filter:
    The page sometimes includes expired roles tagged
    `is-expired-job="true"` (rare but happens during the
    transition between expiration and removal from the listing).
    We filter those out — a researcher should never see a role
    that's already closed.

Output is `outputs/charityjob_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/charityjob_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/charityjob_scraper.py \\
        --fixture outputs/exec_search_html_samples/charityjob_trustees.html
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

CHARITYJOB_BASE = "https://www.charityjob.co.uk"

# CharityJob exposes "friendly" category URLs of the form
# /<role-type>-volunteer-jobs which are their own curated lists of
# trustee-shape vacancies under each title category. They're a
# superset of what `?keywords=<role-type>` would return — CharityJob
# applies semantic similarity inside their indexer rather than just
# substring match — and they overlap surprisingly little:
#
# Page-1 diagnostic (May 2026):
#     /trustee-volunteer-jobs          15 roles (+15 new = 15 cumulative)
#     /chair-volunteer-jobs            15 roles (+11 new = 26 cumulative)
#     /board-volunteer-jobs            15 roles (+ 8 new = 34 cumulative)
#     /treasurer-volunteer-jobs        15 roles (+11 new = 45 cumulative)
#     /governor-volunteer-jobs         15 roles (+15 new = 60 cumulative)
#     /non-executive-volunteer-jobs    15 roles (+15 new = 75 cumulative)
#     /board-member-volunteer-jobs     15 roles (+ 1 new = 76 cumulative)
#     /chairperson-volunteer-jobs       7 roles (+ 5 new = 81 cumulative)
#     /committee-volunteer-jobs        15 roles (+12 new = 93 cumulative)
#
# Single-category coverage (the original implementation) was missing
# 78 of those 93 unique URLs on page 1 alone. Across pagination the
# expected total is 400-600 unique trustee-shape roles vs the 135
# the single-category version returned. /ned-volunteer-jobs was
# tested and dropped — it had only 4 results and was a strict subset
# of /non-executive.
_CATEGORY_URLS: list[str] = [
    f"{CHARITYJOB_BASE}/trustee-volunteer-jobs",
    f"{CHARITYJOB_BASE}/chair-volunteer-jobs",
    f"{CHARITYJOB_BASE}/board-volunteer-jobs",
    f"{CHARITYJOB_BASE}/treasurer-volunteer-jobs",
    f"{CHARITYJOB_BASE}/governor-volunteer-jobs",
    f"{CHARITYJOB_BASE}/non-executive-volunteer-jobs",
    f"{CHARITYJOB_BASE}/board-member-volunteer-jobs",
    f"{CHARITYJOB_BASE}/chairperson-volunteer-jobs",
    f"{CHARITYJOB_BASE}/committee-volunteer-jobs",
]

# Per-category page cap. With ~15 roles per page, a category with 20
# pages would contribute 300 roles — well above any realistic count
# any single category would hit. Hard cap protects against a
# pagination bug pulling forever.
_MAX_PAGES_PER_CATEGORY = 20

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/charityjob_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/charityjob_response_dump.html"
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


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _split_org_and_location(combined: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Split "Org Name, Location" into (org, location).

    Splits on the LAST comma since some org names contain commas
    themselves (e.g. "Smith, Jones & Co"). If no comma present,
    the whole string is treated as the org with no location.
    """
    if not combined:
        return None, None
    if "," not in combined:
        return combined.strip(), None
    head, _, tail = combined.rpartition(",")
    return head.strip() or None, tail.strip() or None


def parse_card(article: Tag) -> Optional[Role]:
    """Parse one `<article class="job-card-wrapper ...">` into a Role.

    Returns None for cards that are missing a title/url or are
    flagged is-expired-job="true".
    """
    # Skip expired roles. CharityJob's lists occasionally include
    # roles that have just closed but haven't been swept off the
    # page yet — we don't want them in the matcher's output.
    if article.get("is-expired-job") == "true":
        return None

    role = Role()

    # Title: prefer the visible <span class="hidden-xs hidden-sm">,
    # fall back to the mobile <a class="hidden-md hidden-lg"> link.
    # Both have the same text content; we just need whichever's
    # present.
    title_div = article.find("div", class_="job-title")
    if title_div:
        # Order matters: prefer the desktop span (cleaner text,
        # typically shorter trailing whitespace).
        title_span = title_div.find("span", class_="hidden-xs")
        if title_span:
            role.role_title = clean_text(title_span.get_text(" ", strip=True)) or None
        if not role.role_title:
            mobile_a = title_div.find("a", class_="hidden-md")
            if mobile_a:
                role.role_title = clean_text(mobile_a.get_text(" ", strip=True)) or None

    # Role URL. The card's title <a> or the more-info link both
    # point at /volunteer-jobs/<org-slug>/<role-slug>/<id>. Either
    # works — pick the first href matching that pattern.
    detail_link = article.find(
        "a",
        href=re.compile(r"/volunteer-jobs/[^/]+/[^/]+/\d+"),
    )
    if detail_link:
        href = detail_link.get("href")
        # Strip any ?tsId= tracking query string for cleaner cache
        # keys. The detail page works identically with or without it.
        if href and "?" in href:
            href = href.split("?", 1)[0]
        role.role_url = abs_url(href, CHARITYJOB_BASE)

    # Organisation + location are combined in <div class="organisation">.
    org_div = article.find("div", class_="organisation")
    if org_div:
        combined = clean_text(org_div.get_text(" ", strip=True))
        role.charity_name, role.location = _split_org_and_location(combined)

    # Salary / remuneration: <div class="job-summary-item">
    # contains an icon-pound prefix and a <span> with the text.
    for item in article.find_all("div", class_="job-summary-item"):
        span = item.find("span")
        if span and span.get_text(strip=True):
            role.salary = clean_text(span.get_text(" ", strip=True)) or None
            break

    # Closing date proxy: the "closing" job-type pill ("Closing in
    # 4 days"). CharityJob doesn't expose a precise closing date on
    # the listing card — that's on the detail page. The "Closing in
    # N days" text is good enough as a freshness signal for the
    # matcher's downstream date filter.
    closing_pill = article.find("div", class_="job-type closing")
    if closing_pill:
        role.closing_date = clean_text(closing_pill.get_text(" ", strip=True)) or None

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all non-expired role cards from a saved or freshly-
    fetched HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    articles = soup.find_all("article", class_="job-card-wrapper")
    parsed = [parse_card(a) for a in articles]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/charityjob_trustee_roles.csv."""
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
                # CharityJob listing cards don't have a time
                # commitment field; the detail page might. Left
                # blank to keep the scrape to one HTTP request
                # per page.
                "time_commitment": None,
                "closing_date": r.closing_date,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "charityjob",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def _fetch_category(
    base_url: str,
    seen_urls: set[str],
    dump_first_page: bool = False,
) -> tuple[list[Role], list[str]]:
    """Fetch + parse all pages for one category URL. Stops at first
    empty page or _MAX_PAGES_PER_CATEGORY, whichever comes first.

    `seen_urls` is mutated in-place so subsequent categories don\'t
    re-add roles that are also surfaced by an earlier category — a
    role appearing under /trustee-volunteer-jobs AND /chair-volunteer-jobs
    gets recorded once, attributed to whichever category found it
    first.
    """
    category_roles: list[Role] = []
    logs: list[str] = []
    for page in range(1, _MAX_PAGES_PER_CATEGORY + 1):
        url = base_url if page == 1 else f"{base_url}?page={page}"
        logs.append(f"  page {page}: fetching {url}")
        final_url, status, html, error = _http_get(url)
        if error or not html:
            logs.append(f"    ERROR on page {page}: {error}")
            # Treat as end-of-pagination rather than hard failure —
            # we\'d rather get pages 1..N-1 than throw away the lot
            # for this category.
            break
        # Dump page 1 of the FIRST category we hit as a diagnostic
        # baseline (typically /trustee-volunteer-jobs). Per-category
        # dumps would be too much disk noise across 9 categories.
        if dump_first_page and page == 1:
            _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
            _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
            logs.append(f"    raw page 1 saved to {_RESPONSE_DUMP_PATH}")
        page_roles = parse_html(html)
        # Dedup across BOTH pages-within-category AND across categories.
        # CharityJob surfaces some "featured" or popular roles in
        # multiple categories (e.g. a "Chair of Trustees" listing
        # appears under both /trustee and /chair). Single shared
        # seen_urls set means we only emit each role once.
        new_roles = []
        for r in page_roles:
            if r.role_url and r.role_url not in seen_urls:
                seen_urls.add(r.role_url)
                new_roles.append(r)
        logs.append(
            f"    HTTP {status}, {len(page_roles)} cards parsed, "
            f"{len(new_roles)} new (after cross-category dedup)"
        )
        if len(new_roles) == 0:
            # Empty (or fully-duplicate) page = end of results for
            # this category. Most categories saturate in 1-5 pages.
            logs.append("    no new roles — stopping pagination for this category")
            break
        category_roles.extend(new_roles)
    return category_roles, logs


def _fetch_all_pages() -> tuple[list[Role], list[str]]:
    """Fetch + parse all pages across all configured category URLs.

    Returns (combined_roles, log_lines) — log_lines accumulates
    per-category and per-page status info for the main() caller
    to print.
    """
    all_roles: list[Role] = []
    seen_urls: set[str] = set()
    logs: list[str] = []
    for i, base_url in enumerate(_CATEGORY_URLS):
        # Pretty short category label for the log: the URL slug.
        slug = base_url.rsplit("/", 1)[-1]
        logs.append(f"\n=== category: {slug} ===")
        category_roles, category_logs = _fetch_category(
            base_url,
            seen_urls,
            dump_first_page=(i == 0),
        )
        logs.extend(category_logs)
        logs.append(
            f"  category total: {len(category_roles)} new roles "
            f"(running total across all categories: {len(seen_urls)})"
        )
        all_roles.extend(category_roles)
    return all_roles, logs


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=1 card
        2 — live fetch failed (network error before any roles)
        3 — live fetch returned pages but parsed 0 cards total
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixture",
        type=Path,
        default=None,
        help=(
            "Parse a saved single-page HTML fixture instead of "
            "fetching all pages live. Useful for offline testing "
            "of the parser; doesn't exercise the pagination loop."
        ),
    )
    args = parser.parse_args()

    if args.fixture:
        if not args.fixture.exists():
            raise SystemExit(f"Fixture not found: {args.fixture}")
        with args.fixture.open(encoding="utf-8") as fh:
            html = fh.read()
        kept = parse_html(html)
        kept_trustee = [r for r in kept if _is_trustee_shaped(r.role_title)]
        dropped = len(kept) - len(kept_trustee)
        print(f"Parsed {len(kept)} cards from fixture; "
              f"{len(kept_trustee)} match trustee-shape, {dropped} dropped.")
        write_csv(kept_trustee)
        return 0

    print("  CharityJob trustee scrape (paginated)")
    all_roles, logs = _fetch_all_pages()
    for line in logs:
        print(line)

    if not all_roles:
        print("    No roles fetched — keeping previous CSV in place.")
        return 2

    kept_trustee = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
    dropped = len(all_roles) - len(kept_trustee)
    print(f"\nLive fetch: {len(all_roles)} cards across all pages; "
          f"{len(kept_trustee)} match trustee-shape, {dropped} dropped.")

    if len(kept_trustee) == 0:
        print("    No trustee-shaped roles — keeping previous CSV in place.")
        return 3

    write_csv(kept_trustee)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
