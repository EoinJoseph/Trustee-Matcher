"""
Scrape governor / trustee roles from MyNewTerm.

Why this scraper exists:
    MyNewTerm is a UK education-sector job board for schools,
    academies, and multi-academy trusts (including Brunel
    Academies Trust — so this single scraper covers both
    "MyNewTerm" and the "Brunel Jobs" entry on TU's original
    source list). Their /search/category-governor-trustee URL
    pre-filters to governor + trustee volunteer roles, which is
    exactly what the matcher cares about.

    Volume varies seasonally — typically 20-80 currently-open
    school governor / trustee roles, peaking before each
    academic term starts. School governance is a major slice of
    the UK trustee market and not covered by any of our other
    sources.

    THIS IS AN SPA. The static HTML shell contains no role data;
    cards are fetched client-side via JavaScript after page load.
    We use `playwright_fetcher.fetch_rendered_html` to drive a
    headless Chromium browser through the JS, then parse the
    fully-rendered DOM with BeautifulSoup as usual.

⚠️ SELECTORS NEED VERIFICATION ⚠️

    This scraper was written without being able to run Playwright
    locally (Cowork sandbox blocks the chromium binary download).
    The CSS selectors below are best-guess based on the static
    shell I could see (`.list-box-viewing-grid-search-results`,
    `.card.shadow`, `.card-body`). They may need adjustment after
    the first Playwright run on real rendered HTML.

    Verification protocol on Windows / Fly.io:
        1. pip install playwright && python -m playwright install chromium
        2. python backend/app/matcher/mynewterm_scraper.py
        3. If exit code is 3 ("parsed 0 cards"), open the saved
           response dump at outputs/mynewterm_response_dump.html
           in a browser, inspect the actual rendered card structure,
           and adjust the selectors in `parse_card` + `parse_html`
           below.
        4. Re-run until cards parse successfully.

Output is `outputs/mynewterm_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/mynewterm_scraper.py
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
from playwright_fetcher import (
    PlaywrightUnavailable,
    fetch_rendered_html,
)
from scraper_utils import abs_url, clean_text

MYNEWTERM_BASE = "https://mynewterm.com"
LISTINGS_URL = f"{MYNEWTERM_BASE}/search/category-governor-trustee"

# CSS selector to wait for — verified 14 May 2026 against the
# real MyNewTerm rendered HTML. Each role is rendered as a
# `.card.vacancy-card-list.shadow` with 20 cards per page.
_WAIT_FOR_SELECTOR = ".card.vacancy-card-list, .card.vacancy-card-list.shadow"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/mynewterm_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/mynewterm_response_dump.html"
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

# Soft warn-on-miss — the URL is already curated to
# governor/trustee category, so we don't reject non-matching
# titles. Warning logs flag taxonomy drift.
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
    school_name: Optional[str] = None
    location: Optional[str] = None
    closing_date: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _first_match_text(
    card: Tag,
    candidates: list[str],
) -> Optional[str]:
    """Try a list of CSS selectors against the card; return the
    first non-empty text match. Defensive against MyNewTerm
    changing its selectors.
    """
    for sel in candidates:
        el = card.select_one(sel)
        if el is not None:
            text = clean_text(el.get_text(" ", strip=True))
            if text:
                return text
    return None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `.card.vacancy-card-list.shadow` into a Role.

    Verified 14 May 2026 against real rendered HTML. MyNewTerm uses
    Bootstrap utility classes with custom semantic suffixes; the
    selectors below are based on the diagnostic class counts (the
    repeating-by-20 classes correspond to one element per card).

    Inner layout per the diagnostic:
        .card.vacancy-card-list.shadow
          .row.no-gutters
            .col-md-2 .card-img-top     (school logo / branding)
            .col-md-10 .card-block
              .card-text
                .row
                  .col-md-8
                    .stronger.orange-text.ft-size-26   ← role title (desktop)
                    .stronger.orange-text.ft-size-20   ← role title (mobile)
                    .stronger.ft-size-18               ← school / employer name
                    .dark-gray-text-strict             ← location / details prose
                  .col-auto.text-center
                    .thumbs-job-post2-auto-big         ← logo thumbnail
    """
    role = Role()

    # Role title — try desktop-size title first (.ft-size-26), fall
    # back to mobile-size (.ft-size-20). Both have .stronger.orange-text.
    role.role_title = _first_match_text(
        card,
        [
            ".stronger.orange-text.ft-size-26",
            ".stronger.orange-text.ft-size-20",
            ".stronger.orange-text",
        ],
    )

    # School / trust name — the .stronger.ft-size-18 paragraph (not
    # orange — that's the role title's distinguishing class). Falls
    # back to any .stronger without .orange-text.
    role.school_name = _first_match_text(
        card,
        [
            ".stronger.ft-size-18",
            ".stronger:not(.orange-text)",
        ],
    )

    # Location lives in the dark-gray prose section. MyNewTerm
    # bundles location + commitment + skills in one block; the
    # semantic ranker reads the lot.
    role.location = _first_match_text(
        card,
        [
            ".dark-gray-text-strict",
            ".dark-gray-text",
        ],
    )

    # Closing date — try a few selectors; not all cards expose one
    # on the listing page.
    role.closing_date = _first_match_text(
        card,
        [
            ".closing-date",
            "[class*='closing']",
            "time",
        ],
    )

    # Role URL — MyNewTerm wraps the entire card in an anchor
    # (the .clickable.box class on the .list-item wrapper). Look
    # for the first internal link; fall back to data attributes.
    link = card.find("a", href=True)
    if link:
        href = link.get("href", "").strip()
        if href:
            role.role_url = abs_url(href, MYNEWTERM_BASE)

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all role cards from rendered MyNewTerm HTML.

    Verified container selector: `.card.vacancy-card-list`. Fallbacks
    cover the off-chance MyNewTerm renames or restructures.
    """
    soup = BeautifulSoup(html, "html.parser")
    cards: list[Tag] = []
    for selector in [
        ".card.vacancy-card-list",
        "li.list-item.job-viewer .card",
        ".list-item.job-viewer",
        ".card.shadow",
    ]:
        matches = soup.select(selector)
        if matches:
            cards = matches
            break
    parsed = [parse_card(c) for c in cards]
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
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                "charity_name": r.school_name,
                "location": r.location,
                "time_commitment": None,
                "closing_date": r.closing_date,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "mynewterm",
                "scraped_at": timestamp,
                "salary": None,
                "sector": "Education / Schools",
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=1 card
        2 — live fetch failed (incl. playwright unavailable)
        3 — live fetch rendered but parsed 0 cards (likely
            selectors need verification — see top-of-file
            verification protocol)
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
        print(f"Parsed {len(roles)} cards from fixture; "
              f"{warned} title(s) not matching trustee-shape regex.")
        write_csv(roles)
        return 0

    print(f"  fetching {LISTINGS_URL} via Playwright")
    try:
        html, error = fetch_rendered_html(
            LISTINGS_URL,
            wait_for_selector=_WAIT_FOR_SELECTOR,
        )
    except PlaywrightUnavailable as exc:
        print(f"    ERROR: {exc}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2

    if error or not html:
        print(f"    ERROR: {error}")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    print(f"    rendered {len(html):,} bytes, saved to {_RESPONSE_DUMP_PATH}")

    roles = parse_html(html)
    warned = sum(1 for r in roles if not _is_trustee_shaped(r.role_title))
    print(f"\nLive fetch: {len(roles)} card(s); "
          f"{warned} title(s) not matching trustee-shape regex.")

    if len(roles) == 0:
        print("    No cards parsed - check response dump and verify "
              "selectors per the verification protocol in this file's "
              "docstring. Keeping previous CSV in place.")
        return 3

    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
