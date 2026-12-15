"""
Scrape trustee / chair / NED / board roles from Prospectus's public
jobs board (https://www.prospect-us.co.uk/).

Why this scraper exists:
    Prospectus is a major UK third-sector recruitment firm. They
    publish all current trustee-shaped vacancies on their public
    jobs board with a `_job_categories=trustees` filter URL. Their
    own categorisation is curated — explicit "Trustees" and "Board"
    categories — and verified empirically:

        - 8 URLs in the `board` filter
        - 9 URLs in the `trustees` filter
        - All 8 board URLs are ALSO in trustees
        - 1 URL is in trustees only (not board)

    So `trustees` is a strict superset of `board`. Using the
    trustees URL alone gives full coverage with one HTTP request
    per scrape.

Why we trust Prospectus's filter URL (and DON'T regex-filter on top):
    Same logic as Peridot and Perrett Laver — Prospectus's own
    classification is more accurate than our regex would be. If
    they decide a role is a trustee opportunity, we honour that.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/prospectus_trustees.html`):

Prospectus is a WordPress site with the WP Grid Builder plugin.
Each role is an `<article class="wpgb-card ...">` containing
nested `wpgb-block-N` divs. The block numbers are theme-specific
and could drift if Prospectus restyles, so we anchor on the
inner `<h3>` for title + URL and on stable class fragments
(closing-date, wpgb-block-term) for the other fields.

    <article class="wpgb-card wpgb-card-21 wpgb-post-N">
      <div class="wpgb-card-wrapper">
        <div class="wpgb-card-inner">
          <div class="wpgb-card-content ...">
            <div class="wpgb-card-body">
              <div class="wpgb-block-24">
                <div class="wpgb-block-42 ...">
                  <h3 class="wpgb-block-39">
                    <a href="https://www.prospect-us.co.uk/job/N-slug/">
                      Title
                    </a>
                  </h3>
                  <div class="wpgb-block-35">Job #N</div>
                </div>
                <div class="wpgb-block-1 ...">
                  <div class="wpgb-block-2">
                    <div class="wpgb-block-3">
                      <div class="wpgb-block-14"><img .../></div>
                    </div>
                    <div class="wpgb-block-5">
                      <div class="wpgb-block-10">Location text</div>
                    </div>
                  </div>
                  <div class="wpgb-block-13">
                    <div class="wpgb-block-15">
                      <div class="wpgb-block-16"><img .../></div>
                    </div>
                    <div class="wpgb-block-17">
                      <div class="wpgb-block-30">
                        <span class="wpgb-block-term">Category name</span>
                      </div>
                    </div>
                  </div>
                  <div class="wpgb-block-18">
                    <div class="wpgb-block-19">
                      <div class="wpgb-block-20"><img .../></div>
                    </div>
                    <div class="wpgb-block-21">
                      <div class="wpgb-block-33">Salary/remuneration</div>
                    </div>
                  </div>
                </div>
                <div class="wpgb-block-4 ...">
                  <p class="wpgb-block-40">Description preview...</p>
                  ...
                </div>
                <div class="wpgb-block-28 ...">
                  ...
                  <strong class="closing-date">Closing: 02 Jun</strong>
                  (or class="closing-soon-date" for soon-closing)
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </article>

Charity name extraction:
    Prospectus does NOT expose the hiring organisation as a
    discrete field on the listing card. The title is just the role
    ("Chair", "Trustees") with the organisation only mentioned
    inside the description text. Rather than try to regex-extract
    the org name from the description (brittle), we leave
    charity_name blank and rely on Sonnet to pick it up from the
    description content during scoring — the description preview
    typically opens with the organisation's name.

Pagination:
    Prospectus's pagination is for ALL jobs across the site, NOT
    for the filtered subset. Empirically verified: page 2 with the
    trustees filter applied returns ZERO trustee URLs. All trustee
    roles are on page 1 of the filtered URL.

    If Prospectus ever crosses ~20 trustee roles (unlikely — they
    typically have 5-15 board-shaped openings), we'd need to revisit
    pagination. For now we deliberately fetch page 1 only.

Output is `outputs/prospectus_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/prospectus_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/prospectus_scraper.py \\
        --fixture outputs/exec_search_html_samples/prospectus_trustees.html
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

PROSPECTUS_BASE = "https://www.prospect-us.co.uk"
# Trustees category URL — see top-of-file docstring for why we
# use trustees alone rather than combining board + trustees.
LISTINGS_URL = f"{PROSPECTUS_BASE}/job/?_job_categories=trustees"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/prospectus_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/prospectus_response_dump.html"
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

# Soft warn-on-miss trustee-shape regex. Prospectus's "trustees"
# category is curated, so we trust the URL filter and don't gate
# on this — but we log a warning when a title doesn't match so a
# future taxonomy drift is visible.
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
    sector: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _strip_closing_prefix(text: str) -> str:
    """Strip the literal "Closing:" prefix from a date string.

    Prospectus renders closing dates as "Closing: 02 Jun". We
    keep only the date portion for the CSV — match_advertised's
    date parser handles "02 Jun" but not the prefix.
    """
    return re.sub(r"^\s*closing\s*:\s*", "", text, flags=re.IGNORECASE).strip()


def parse_card(article: Tag) -> Optional[Role]:
    """Parse one `<article class="wpgb-card ...">` into a Role.

    Returns None for cards missing both a title and a link.
    """
    role = Role()

    # Title + URL: <h3 class="wpgb-block-39"><a href="...">Title</a></h3>
    # The exact wpgb-block-N number could drift if Prospectus restyles
    # so we anchor on the <h3> tag directly within the article — there's
    # only one per card and it always contains the title link.
    h3 = article.find("h3")
    title_link = h3.find("a") if h3 else None
    if title_link:
        role.role_title = clean_text(title_link.get_text(" ", strip=True)) or None
        role.role_url = abs_url(title_link.get("href"), PROSPECTUS_BASE)

    # Sector / category: the wpgb-block-term span. Prospectus uses
    # taxonomy classification names like "Leadership and Board" here.
    sector_span = article.find("span", class_="wpgb-block-term")
    if sector_span:
        role.sector = clean_text(sector_span.get_text(" ", strip=True)) or None

    # Location and salary are both inside wpgb-block-N divs but the
    # block numbers are theme-specific. We pick them out by their
    # POSITION relative to the icon img tags — Prospectus lays each
    # meta row out as (icon img, value text) pairs in a fixed order:
    # row 1 = location, row 2 = category (already captured above),
    # row 3 = salary/remuneration. So we iterate the wpgb-block-2
    # / wpgb-block-13 / wpgb-block-18 rows and pull the visible
    # text from each. The icon-anchored fields are:
    #   block-10 → location
    #   block-30 → category (already done above)
    #   block-33 → salary
    loc_div = article.find("div", class_="wpgb-block-10")
    if loc_div:
        role.location = clean_text(loc_div.get_text(" ", strip=True)) or None
    salary_div = article.find("div", class_="wpgb-block-33")
    if salary_div:
        role.salary = clean_text(salary_div.get_text(" ", strip=True)) or None

    # Description preview: <p class="wpgb-block-40">First paragraph</p>
    desc = article.find("p", class_="wpgb-block-40")
    if desc:
        role.description = clean_text(desc.get_text(" ", strip=True)) or None

    # Closing date can be either `closing-date` (normal) or
    # `closing-soon-date` (highlighted) — find both class variants.
    closing = article.find("strong", class_="closing-date") or article.find(
        "strong", class_="closing-soon-date"
    )
    if closing:
        raw = clean_text(closing.get_text(" ", strip=True))
        role.closing_date = _strip_closing_prefix(raw) if raw else None

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all listing articles from a saved or freshly-fetched
    HTML string."""
    soup = BeautifulSoup(html, "html.parser")
    # Each role is an <article class="wpgb-card ...">. Scoping by
    # the article tag avoids any chance of picking up other
    # wpgb-cards on the page (related-content widgets, etc).
    articles = soup.find_all("article", class_="wpgb-card")
    parsed = [parse_card(a) for a in articles]
    return [r for r in parsed if r is not None]


_EMPTY_LISTING_RE = re.compile(r"no results match your search criteria", re.IGNORECASE)


def is_empty_listing(html: str) -> bool:
    """True when the page is Prospectus's own 'no results' state."""
    return bool(_EMPTY_LISTING_RE.search(html or ""))


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/prospectus_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                # Prospectus doesn't expose org as a discrete field.
                # Sonnet picks it up from the description during
                # scoring. See top-of-file docstring.
                "charity_name": None,
                "location": r.location,
                "time_commitment": None,
                "closing_date": r.closing_date,
                "description": r.description,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "prospectus",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": r.sector,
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
        kept = parse_html(html)
        warned = sum(1 for r in kept if not _is_trustee_shaped(r.role_title))
        print(f"Parsed {len(kept)} cards from fixture; "
              f"{warned} title(s) not matching trustee-shape regex "
              f"(kept on Prospectus's authority).")
        write_csv(kept)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place — non-zero exit)")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_card_marker = 'wpgb-card' in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains wpgb-card class: {has_card_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    kept = parse_html(html)
    warned = sum(1 for r in kept if not _is_trustee_shaped(r.role_title))

    print(f"\nLive fetch: {len(kept)} card(s) parsed; "
          f"{warned} title(s) not matching trustee-shape regex.")

    if len(kept) == 0:
        # Prospectus says so when the Trustees category is simply empty
        # (as on 1 Dec 2026). That's a real answer: write an empty CSV
        # so old roles stop being matched. Anything else means the page
        # changed, so keep the previous CSV and report a failure.
        if is_empty_listing(html):
            print("    Prospectus has no trustee roles listed right now.")
            write_csv([])
            return 0
        print("    No cards parsed — keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
