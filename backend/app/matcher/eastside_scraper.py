"""
Scrape trustee / chair / NED / board roles from Eastside People's
social-sector vacancies page (https://eastsidepeople.org/).

Why this scraper exists:
    Eastside People is a UK third-sector recruitment specialist with
    a particularly strong focus on trustee, chair, and board-member
    placements. Their public vacancies page lists ALL current
    openings (typically a mix of senior exec hires and board roles)
    organised under two headings:

        - Open Vacancies     (typically 3-10 current roles)
        - Closed Vacancies   (a deep archive — 100+ historical)

    We scrape the Open Vacancies section only and filter to
    trustee-shape titles. Closed roles are deliberately ignored —
    they're useful as a portfolio showcase for Eastside but
    irrelevant to a researcher building a candidate's shortlist.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/eastside_people.html`):

The /social-sector-vacancies/ page renders all current and closed
vacancies as a flat list of `<div class="card">` containers,
grouped under `<h2 class="fancy">Open Vacancies</h2>` and
`<h2 class="fancy">Closed Vacancies</h2>` headings inside parent
`<div class="contents">` blocks.

    <div class="contents">
      <h2 class="fancy">Open Vacancies</h2>
      <div class="grid flex-row">
        <div class="card" data-contract="hybrid" data-location="...">
          <div class="inner flex-row">
            <div class="left bg-white">
              <div class="meta">
                <h3>Lymphoma Action</h3>
                <p class="name">Trustee with Marketing expertise</p>
                <p class="location">Location: Hybrid</p>
                <p class="contract">Work Type: Hybrid</p>
                <p class="date bold">Closing Date: 08 June 2026</p>
              </div>
              <div class="logo"><img ... /></div>
            </div>
            <div class="right">
              <div class="link">
                <a class="button arrow white"
                   href="https://eastsidepeople.org/vacancy/<slug>/">
                  View Role
                </a>
              </div>
              <a class="cover" href=".../<slug>/">Lymphoma Action</a>
            </div>
          </div>
        </div>
        ...more cards...
      </div>
    </div>

Field swap handling:
    Eastside's content editors occasionally swap the h3 (charity)
    and p.name (role) fields. Observed example from the May 2026
    fixture: a card with h3="Treasurer" and
    p.name="Merton Connected" — should have been the other way
    round.

    Detection heuristic: if p.name's text doesn't match the
    trustee-shape regex but h3's does, treat them as swapped.
    This catches the Merton case AND any future similar mistakes
    without affecting the (much more common) correctly-laid-out
    cards.

Output is `outputs/eastside_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/eastside_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/eastside_scraper.py \\
        --fixture outputs/exec_search_html_samples/eastside_people.html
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

EASTSIDE_BASE = "https://eastsidepeople.org"
LISTINGS_URL = f"{EASTSIDE_BASE}/social-sector-vacancies/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/eastside_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/eastside_response_dump.html"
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

# Trustee-shape regex used both for filtering and for the field-swap
# detection heuristic.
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
    closing_date: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _strip_prefix(text: Optional[str], prefix: str) -> Optional[str]:
    """Strip a "Label:" prefix (case-insensitive, tolerant of
    whitespace) from a string. Returns None unchanged."""
    if text is None:
        return None
    return re.sub(rf"^\s*{re.escape(prefix)}\s*:\s*", "", text, flags=re.IGNORECASE).strip() or None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one <div class="card"> from the Open Vacancies section.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    # The card's metadata lives in a single .meta div with one of each
    # of h3/p.name/p.location/p.contract/p.date.
    meta = card.find("div", class_="meta")
    if meta is None:
        return None

    h3_text = (
        clean_text(meta.find("h3").get_text(" ", strip=True))
        if meta.find("h3")
        else None
    )
    name_p = meta.find("p", class_="name")
    name_text = clean_text(name_p.get_text(" ", strip=True)) if name_p else None

    # Field-swap heuristic: Eastside's content editors occasionally
    # invert h3 (intended: charity) and p.name (intended: role).
    # If the p.name text doesn't look trustee-shaped but the h3 text
    # does, swap them. Common case (no swap) is the default branch.
    if name_text and not _is_trustee_shaped(name_text) and _is_trustee_shaped(h3_text):
        role.role_title = h3_text
        role.charity_name = name_text
    else:
        role.role_title = name_text
        role.charity_name = h3_text

    loc_p = meta.find("p", class_="location")
    role.location = _strip_prefix(
        clean_text(loc_p.get_text(" ", strip=True)) if loc_p else None,
        "Location",
    )

    contract_p = meta.find("p", class_="contract")
    role.time_commitment = _strip_prefix(
        clean_text(contract_p.get_text(" ", strip=True)) if contract_p else None,
        "Work Type",
    )

    date_p = meta.find("p", class_="date")
    if date_p:
        raw_date = clean_text(date_p.get_text(" ", strip=True))
        # The date field's text can be either "Closing Date: 08 June 2026"
        # or "Vacancy Closed". The latter only appears in the Closed
        # Vacancies section (which we filter out by section heading
        # anyway), but handle gracefully if it ever leaks through.
        if raw_date and "closed" not in raw_date.lower():
            role.closing_date = _strip_prefix(raw_date, "Closing Date")

    # Role URL: prefer the "View Role" button link; fall back to the
    # full-card cover link if present.
    view_link = card.find("a", class_="button")
    cover_link = card.find("a", class_="cover")
    href = (view_link or cover_link).get("href") if (view_link or cover_link) else None
    role.role_url = abs_url(href, EASTSIDE_BASE)

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse OPEN vacancies only — explicitly skip the Closed section.

    The page contains two sections under `<div class="contents">`
    blocks, distinguished by the `<h2 class="fancy">` heading text.
    We walk only the section(s) whose heading contains "open" and
    skip "closed" (and any future "draft"/"archived"/etc).
    """
    soup = BeautifulSoup(html, "html.parser")
    roles: list[Role] = []
    for section in soup.find_all("div", class_="contents"):
        h2 = section.find("h2", class_="fancy")
        if h2 is None:
            continue
        heading = h2.get_text(strip=True).lower()
        if "open" not in heading or "closed" in heading:
            # Only walk OPEN sections — "Closed Vacancies" is a
            # historical archive of placements Eastside has filled,
            # not a list of currently-available roles for a
            # researcher to send candidates to.
            continue
        for card in section.find_all("div", class_="card"):
            parsed = parse_card(card)
            if parsed is not None:
                roles.append(parsed)
    return roles


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/eastside_trustee_roles.csv."""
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
                "closing_date": r.closing_date,
                # Eastside listing cards don't expose a description
                # preview, charity URL, salary, or sector — the
                # detail page would have them but we trade
                # completeness for one HTTP request per scrape.
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "eastside",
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
        kept = parse_html(html)
        # Filter to trustee-shaped only, with warning on titles
        # we drop so we can spot Eastside taxonomy drift.
        kept_trustee = [r for r in kept if _is_trustee_shaped(r.role_title)]
        dropped = len(kept) - len(kept_trustee)
        print(f"Parsed {len(kept)} OPEN cards; "
              f"{len(kept_trustee)} match trustee-shape regex, "
              f"{dropped} dropped (non-trustee).")
        write_csv(kept_trustee)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place — non-zero exit)")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_open_marker = "Open Vacancies" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains 'Open Vacancies' heading: {has_open_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    kept = parse_html(html)
    kept_trustee = [r for r in kept if _is_trustee_shaped(r.role_title)]
    dropped = len(kept) - len(kept_trustee)
    print(f"\nLive fetch: {len(kept)} OPEN cards parsed; "
          f"{len(kept_trustee)} match trustee-shape, {dropped} dropped.")

    if len(kept_trustee) == 0:
        print("    No trustee-shaped cards — keeping previous CSV in place.")
        return 3

    write_csv(kept_trustee)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
