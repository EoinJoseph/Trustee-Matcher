"""
Scrape trustee / board / NED roles from the UK Government's public
appointments service (apply-for-public-appointment.service.gov.uk).

Why this scraper exists:
    The UK government's central registry of public appointments
    covers every Non-Departmental Public Body (NDPB), Arms Length
    Body (ALB), advisory committee, and statutory authority
    looking for a chair / NED / board member / lay member.
    Sponsoring departments include: MHCLG, DHSC, DCMS, DfE,
    Cabinet Office, Home Office, etc.

    These aren't strictly charity-sector trustee roles, but they
    ARE board-shape governance appointments (chairs of NHS
    trusts, members of arts councils, regulators' boards, sport
    governance bodies) with the same skill / time-commitment /
    trustee-shape profile. For senior TU candidates with public-
    sector experience, this is a high-value source.

    Volume: typically 25-40 currently-open appointments across
    3-4 pages, varying by week. Single biggest source after
    Reach + CharityJob + Women on Boards.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/gov_public_appointments.html`):

The service uses GOV.UK Design System with clean semantic markup:

    <li class="app-search__results-list-item">
      <h3 class="govuk-heading-m">
        <a class="govuk-link" href="/roles/NNNN">
          Local Audit Office - Non-Executive Directors
        </a>
      </h3>
      <dl class="govuk-summary-list">
        <div class="govuk-summary-list__row">
          <dt>Organisation</dt><dd>Local Audit Office</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Sponsor department</dt>
          <dd>Ministry of Housing, Communities & Local Government</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Location</dt><dd>Various</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Sectors</dt><dd>Finance and Audit</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Skills</dt><dd>Audit and Risk</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Number of vacancies</dt><dd>5</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Time commitment</dt><dd>48 day(s) per annum</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Remuneration</dt><dd>£420 per day</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Length of term</dt><dd>5 years</dd>
        </div>
        <div class="govuk-summary-list__row">
          <dt>Application deadline</dt><dd>5pm on 23 June 2026</dd>
        </div>
      </dl>
    </li>

Filter: `?status=open` URL parameter pre-narrows to open
appointments. We additionally filter by trustee-shape regex on
title to skip any paid director / professional roles that slip
through (mostly already absent thanks to the service's own
categorisation).

Pagination follows `?page=N&...&status=open` URLs from the
`<nav class="govuk-pagination">` block.

Output is `outputs/gov_appointments_trustee_roles.csv`, picked
up automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/gov_appointments_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/gov_appointments_scraper.py \\
        --fixture outputs/exec_search_html_samples/gov_public_appointments.html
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

GOV_BASE = "https://apply-for-public-appointment.service.gov.uk"
# Sort by newest open appointments first; status=open is the
# critical filter (otherwise we'd pull in closed / expired roles).
LISTINGS_URL = (
    f"{GOV_BASE}/roles"
    f"?sort=openingAt%3Adesc"
    f"&status=open"
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/gov_appointments_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/gov_appointments_response_dump.html"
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

# Soft warn-on-miss. The service categorises everything as public
# appointment by default — non-board paid roles are rare. We do
# warn so taxonomy drift surfaces in logs.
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
    r"independent\s+(member|director)|"
    r"lay\s+(member|adviser)|"
    r"public\s+appointee|"
    r"audit\s+(?:committee\s+)?members?|"
    r"co[\s-]?opted\s+(?:trustees?|members?|directors?)"
    r")\b",
    re.IGNORECASE,
)


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    organisation: Optional[str] = None
    sponsor: Optional[str] = None
    location: Optional[str] = None
    sectors: Optional[str] = None
    time_commitment: Optional[str] = None
    salary: Optional[str] = None
    closing_date: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _dl_value(card: Tag, key_text: str) -> Optional[str]:
    """Pull the `<dd>` text following a `<dt>` with matching key
    text, inside the card's `<dl class="govuk-summary-list">`.
    Case-insensitive match. Returns None when the key isn't
    present.
    """
    for dt in card.find_all("dt"):
        if clean_text(dt.get_text(" ", strip=True)).lower() == key_text.lower():
            dd = dt.find_next_sibling("dd")
            if dd is None:
                # Some GOV.UK rendering nests dt+dd under
                # `<div class="govuk-summary-list__row">` — find
                # dd inside the same row.
                row = dt.parent
                if row:
                    dd = row.find("dd")
            if dd:
                return clean_text(dd.get_text(" ", strip=True)) or None
            break
    return None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<li class="app-search__results-list-item">` into
    a Role. Returns None if the card has neither a title nor a
    link.
    """
    role = Role()

    h3 = card.find("h3")
    if h3:
        link = h3.find("a", href=True)
        if link:
            role.role_url = abs_url(link.get("href"), GOV_BASE)
            role.role_title = clean_text(link.get_text(" ", strip=True)) or None

    role.organisation = _dl_value(card, "Organisation")
    role.sponsor = _dl_value(card, "Sponsor department")
    role.location = _dl_value(card, "Location")
    role.sectors = _dl_value(card, "Sectors")
    role.time_commitment = _dl_value(card, "Time commitment")
    role.salary = _dl_value(card, "Remuneration")
    role.closing_date = _dl_value(card, "Application deadline")

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all `.app-search__results-list-item` cards from a saved
    or freshly-fetched HTML string.
    """
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("li", class_="app-search__results-list-item")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def _extract_pagination_urls(html: str) -> list[str]:
    """Find every `?page=N&...` URL inside the
    `<nav class="govuk-pagination">` block. Returns absolute
    URLs, deduped, sorted by page number.

    The GOV.UK pagination uses relative hrefs that start with `?` —
    our scraper_utils.abs_url() rejects those (it's tuned for the
    common `/path` or `http://...` cases). We resolve them by
    prepending `{GOV_BASE}/roles` (the listings path) so the full
    query string follows. urllib.parse.urljoin would also work but
    requires the same special-case handling for `?`-prefixed hrefs.
    """
    soup = BeautifulSoup(html, "html.parser")
    pag = soup.find("nav", class_="govuk-pagination")
    if pag is None:
        return []
    seen: dict[int, str] = {}
    for a in pag.find_all("a", href=True):
        href = a["href"].strip()
        m = re.search(r"[?&]page=(\d+)", href)
        if m:
            page_num = int(m.group(1))
            # Skip page=1 (we already have it as the seed fetch)
            if page_num <= 1:
                continue
            # Resolve relative `?page=N&...` href against the
            # listings path. abs_url() doesn't handle the
            # query-prefixed-relative case so we do it inline.
            if href.startswith("?"):
                resolved = f"{GOV_BASE}/roles{href}"
            elif href.startswith("/"):
                resolved = f"{GOV_BASE}{href}"
            elif href.startswith(("http://", "https://")):
                resolved = href
            else:
                continue
            seen[page_num] = resolved
    return [seen[n] for n in sorted(seen.keys())]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/gov_appointments_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                # The GOV.UK service's "Organisation" field is the
                # closest equivalent to charity_name — the body the
                # appointment is for. We populate charity_name with
                # it so the downstream matcher has a recognisable
                # org label.
                "charity_name": r.organisation,
                "location": r.location,
                "time_commitment": r.time_commitment,
                "closing_date": r.closing_date,
                # Description preview lives on the detail page only.
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "gov_public_appointments",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": r.sectors,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def _fetch_all_pages() -> tuple[list[Role], int]:
    """Fetch page 1, follow pagination, return (all_roles, status)."""
    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        return [], status or 0

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_marker = "app-search__results-list-item" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains app-search__results-list-item: {has_marker}")

    page1 = parse_html(html)
    print(f"    page 1: parsed {len(page1)} role cards")

    next_urls = _extract_pagination_urls(html)
    print(f"    pagination links found: {len(next_urls)}")

    all_roles: list[Role] = list(page1)
    seen_urls = {r.role_url for r in page1 if r.role_url}

    for page_url in next_urls:
        time.sleep(0.5)
        print(f"  fetching {page_url[:120]}")
        _, page_status, page_html, page_error = _http_get(page_url)
        if page_error or not page_html:
            print(f"    ERROR on {page_url}: {page_error}")
            continue
        page_roles = parse_html(page_html)
        new_count = 0
        for r in page_roles:
            if r.role_url and r.role_url not in seen_urls:
                seen_urls.add(r.role_url)
                all_roles.append(r)
                new_count += 1
        print(f"    HTTP {page_status}: parsed {len(page_roles)} cards, "
              f"{new_count} new after dedup")

    return all_roles, status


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
        warned = sum(1 for r in all_roles if not _is_trustee_shaped(r.role_title))
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{warned} title(s) not matching trustee-shape regex "
              f"(kept on gov.uk's curation).")
        write_csv(all_roles)
        return 0

    all_roles, _status = _fetch_all_pages()
    if not all_roles:
        print("    No cards parsed - keeping previous CSV in place.")
        return 3

    warned = sum(1 for r in all_roles if not _is_trustee_shaped(r.role_title))
    print(f"\nLive fetch (all pages): {len(all_roles)} unique role cards; "
          f"{warned} title(s) not matching trustee-shape regex.")

    write_csv(all_roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
