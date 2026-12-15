"""
Scrape trustee / chair / NED / board roles from Perrett Laver's
plusportal listings.

Why this scraper exists:
    Perrett Laver is a UK exec-search firm with a charity / NED
    practice. They publish current vacancies on their public
    plusportal subdomain at
    https://plusportal.perrettlaver.com/, with a dedicated "Board"
    practice category that pre-filters to chair / trustee / NED /
    governor roles — exactly the shape this matcher cares about.

    Volume is typically low (often a single-digit number of live
    board roles at any moment) but the roles are senior — chairs of
    NHS trusts, university governors, charity board chairs — which
    are exactly the placements that benefit candidates like Robin
    (Big Four tax partner) or Casey (cyber-security senior). One genuine
    high-quality match is more useful than a long tail of unfit
    junior roles.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/perrett_laver_board.html`):

The /PracticeGroup/<uuid> page server-renders all currently-open
opportunities under that practice as a `<div class="vacancy-list">`
block. Each card is a `<div class="vacancy-card ...">` containing:

    <div class="vacancy-card flex-grow-1 w-100 border-1">
      <div class="d-flex justify-content-between gap-2">
        <img class="vacancy-card__image" src="..." />
        <div class="d-none d-lg-flex flex-fill gap-2">
          <div class="d-flex flex-grow-1 flex-column">
            <span class="title text-bold">Trustee</span>
            <span class="subtitle">United Learning</span>
            <span class="subtitle text-black-50">UK</span>
          </div>
          <div>
            <span class="vacancy__pill">GRA-0217</span>
          </div>
        </div>
        <!-- Plus a duplicate mobile-only block with an <a> link -->
        <a class="d-flex d-lg-none ..." href="/VacancyDetail/<uuid>">
          ...
        </a>
      </div>
      ...
      <a class="btn btn-primary btn-description" href="/VacancyDetail/<uuid>">
        Full Description
      </a>
    </div>

The page does NOT include closing date / description / salary on the
listings card — those live on each role's detail page. This scraper
deliberately does NOT follow detail pages: the matcher works with
title + organisation + location + URL, which is enough for the
semantic ranker to score, and not fetching detail pages keeps the
scrape fast (1 HTTP request total) and respectful of Perrett Laver's
servers. Researchers click through to Perrett Laver's own page for
the full role description when they're interested.

Output is `outputs/perrett_laver_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/perrett_laver_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/perrett_laver_scraper.py \\
        --fixture outputs/exec_search_html_samples/perrett_laver_board.html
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

PERRETT_LAVER_BASE = "https://plusportal.perrettlaver.com"
# The "Board" practice URL — Perrett Laver's own categorisation of
# chair / trustee / NED / governor roles. Using this URL (rather than
# the all-vacancies search) means we don't have to second-guess their
# own classification of which roles are "board" vs "executive".
LISTINGS_URL = (
    f"{PERRETT_LAVER_BASE}"
    f"/PracticeGroup/9f11755f-6033-31bc-ec9d-3a19d5ffcead"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/perrett_laver_trustee_roles.csv"
)

# Dump the raw response BEFORE parsing — same diagnostic pattern as
# peridot_scraper.py. If the scraper next misbehaves, the dump file
# is the first thing to look at: identical to a saved-from-browser
# fixture means the parser is broken; different means Perrett Laver
# served us something unexpected.
_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/perrett_laver_response_dump.html"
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
    "reference",
]

# Soft warn-on-miss trustee-shape regex. Perrett Laver's "Board"
# practice is their own curated category, so we trust the URL filter
# and don't gate on this — but we log a warning when a title doesn't
# match, so a future taxonomy drift (e.g. them re-categorising paid
# CEO roles into the Board bucket) is visible.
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
    reference: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    """True if the role title matches the trustee-shape regex.

    Used here only for the warn-on-miss path — Perrett Laver's
    Board-practice URL is already curated, so this scraper does
    NOT reject non-matching titles.
    """
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="vacancy-card ...">` block into a Role.

    Returns None for cards missing both a title and a link.
    """
    role = Role()

    # Title is the first `<span class="title text-bold">`.
    title_span = card.find("span", class_="title")
    if title_span:
        role.role_title = clean_text(title_span.get_text(" ", strip=True)) or None

    # Organisation + location are both <span class="subtitle"> — the
    # first has just `class="subtitle"`, the second has
    # `class="subtitle text-black-50"`. find_all returns them in
    # document order, so [0] = organisation, [1] = location.
    #
    # Some cards on plusportal duplicate the card content into a
    # mobile-only block. To avoid double-counting, we take the FIRST
    # two distinct subtitle spans within the card; the duplicates
    # share the same parent <a> tag with d-lg-none, but their text
    # values are identical so dedup-by-text is the safer move.
    subtitles_seen: list[str] = []
    for span in card.find_all("span", class_="subtitle"):
        text = clean_text(span.get_text(" ", strip=True))
        if text and text not in subtitles_seen:
            subtitles_seen.append(text)
        if len(subtitles_seen) >= 2:
            break
    if len(subtitles_seen) >= 1:
        role.charity_name = subtitles_seen[0]
    if len(subtitles_seen) >= 2:
        role.location = subtitles_seen[1]

    # Reference number is in `<span class="vacancy__pill">`.
    pill = card.find("span", class_="vacancy__pill")
    if pill:
        role.reference = clean_text(pill.get_text(" ", strip=True)) or None

    # Role URL: the first `<a href="/VacancyDetail/...">` in the card.
    # There may be multiple (mobile + desktop variants), all
    # pointing to the same destination — first one is sufficient.
    detail_link = card.find("a", href=re.compile(r"/VacancyDetail/"))
    if detail_link:
        role.role_url = abs_url(detail_link.get("href"), PERRETT_LAVER_BASE)

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all listing cards from a saved or freshly-fetched HTML
    string. Exposed separately so tests can drive parsing off a
    stable fixture.
    """
    soup = BeautifulSoup(html, "html.parser")
    # The vacancy-list container scopes us to the listings area and
    # avoids accidentally picking up cards from header/footer/etc.
    vacancy_list = soup.find(class_="vacancy-list")
    if vacancy_list is None:
        return []
    cards = vacancy_list.find_all("div", class_="vacancy-card")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/perrett_laver_trustee_roles.csv."""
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
                # Perrett Laver's listing cards don't expose
                # time_commitment / closing_date / description /
                # charity_url / salary — those are on the detail
                # page only. Left blank; the matcher tolerates
                # nulls on these fields.
                "time_commitment": None,
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "perrett_laver",
                "scraped_at": timestamp,
                "salary": None,
                "reference": r.reference,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed (any count) OR live fetch returned >=1 card
        2 — live fetch failed (network error, 403/timeout, etc.)
        3 — live fetch returned 200 but parsed 0 cards
            (almost certainly bot detection / WAF interference or
            a page-structure change; the dump at
            outputs/perrett_laver_response_dump.html tells us what
            Perrett Laver actually sent).

    Returning non-zero on live failure matters because
    `refresh_advertised_sources.py` treats non-zero as "scraper
    failed, keep its previous CSV." Without that, a single bad
    fetch would silently overwrite the CSV with header-only and
    every researcher would see Perrett Laver contributing zero
    matches.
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
              f"(kept on Perrett Laver's authority).")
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
    has_vacancy_marker = 'class="vacancy-list' in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains vacancy-list class: {has_vacancy_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    kept = parse_html(html)
    warned = sum(1 for r in kept if not _is_trustee_shaped(r.role_title))

    print(f"\nLive fetch: {len(kept)} card(s) parsed; "
          f"{warned} title(s) not matching trustee-shape regex.")

    if len(kept) == 0:
        # Live returned 200 but zero parsed — almost certainly a
        # WAF challenge page, page-structure change, or empty
        # listings. Don't overwrite the previous CSV.
        print("    No cards parsed — keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
