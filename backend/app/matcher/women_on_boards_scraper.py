"""
Scrape trustee / chair / NED / board roles from Women on Boards UK's
public vacancy board at https://nonexecutiveroles.com/our-vacancy-board/.

Why this scraper exists:
    Women on Boards (trading as "WB Directors" / "nonexecutiveroles.com"
    in 2026) is one of the UK's largest NED + trustee + board-member
    aggregation platforms. Their public vacancy board lists 100+ live
    roles at any moment — at time of writing (May 2026) the header
    says "139 available board positions" — across every UK sector.
    Members get email match alerts, but the listings themselves are
    fully public-readable, no login required.

    Why so much volume? They're a membership-driven org that
    actively solicits board postings from organisations as part of
    their value proposition to members. Many of those orgs would
    otherwise post nowhere public (private to membership), so Women
    on Boards is the only place the role surfaces.

    For TU's matcher this single source is plausibly the biggest
    advertised-pipeline volume contributor by some margin.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/women_on_boards.html`):

The /our-vacancy-board/ page is a paginated WordPress archive.
40 vacancies per page, /our-vacancy-board/page/N/ for N>=2.

    <div class="vacancy-list">
      <div class="item item__featured">
        <div class="item__header">
          <div class="logo">
            <a href="https://nonexecutiveroles.com/vacancy/<slug>/">
              <img alt="<CHARITY>" src="..." />
            </a>
          </div>
          <div class="item__title">
            <h3>CHARITY NAME</h3>
            <div class="item__location">LOCATION</div>
          </div>
        </div>
        <div class="item__info">
          <div class="a"><strong>Sector</strong><br/>SECTOR</div>
          <div class="a"><strong>Role</strong><br/>ROLE TITLE</div>
          <div class="a"><strong>Closing Date</strong><br/>DATE</div>
          <div class="a"><strong>Remuneration</strong><br/>SALARY</div>
          <div class="item__action">
            <a href="..." class="link-btn">View Vacancy</a>
          </div>
        </div>
      </div>
      ...more items...
    </div>

Pagination block at the bottom contains absolute `page/N/` URLs we
follow until exhausted (matches the peridot_scraper.py pattern
introduced 8 May 2026).

Filtering strategy:
    Women on Boards lists ALL sectors, not just charities. We keep a
    role if EITHER:
      - the sector is one of the charity-shaped buckets (NGO/NFP,
        Education, Health, Social Care, Heritage, Sport,
        Government/Public — covers the bulk of TU-relevant roles),
        OR
      - the role title is trustee-shape (catches Health/Medical-
        sector NHS trust chair roles etc that genuinely are trustee
        appointments but get bucketed by sector rather than role).
    Dropped counts are logged so we can spot taxonomy drift.

Output is `outputs/women_on_boards_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/women_on_boards_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/women_on_boards_scraper.py \\
        --fixture outputs/exec_search_html_samples/women_on_boards.html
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

WOB_BASE = "https://nonexecutiveroles.com"
LISTINGS_URL = f"{WOB_BASE}/our-vacancy-board/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/women_on_boards_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/women_on_boards_response_dump.html"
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

# Trustee-shape regex — keeps roles whose title looks board-shaped
# even if the sector taxonomy doesn't classify them as NGO/charity.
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

# Sector buckets we keep. Women on Boards' sector taxonomy is about
# the ORGANISATION's primary sector, not the role-type. So the
# trustee-shape regex on titles is unhelpful here — every role on
# WoB is titled Board Member / Board Chair / Treasurer / Committee
# Member regardless of whether the org is a charity or a private
# real-estate fund. The role-type filter would let through all 139
# vacancies; the sector filter is the only way to narrow to actually
# trustee-relevant roles.
#
# Sectors INCLUDED (charity-relevant): NGO/NFP, Education (academies
# + universities), Health (NHS trusts), Heritage, Social Care, Sport
# (sport governance bodies, often charities), Government/Public
# (public boards, trustee-adjacent), Creative (arts charities),
# Real Estate/Housing (Housing Associations are charity-equivalent).
#
# Sectors EXCLUDED (pure private): Financial Services, Professional
# Services, Agriculture, Transport, Defence, Technology, Media,
# Manufacturing, Energy, Hospitality, Mining, Retail, Wholesale,
# Utilities, Science/Engineering.
_CHARITY_SECTORS = {
    "NGO / NFP / Other Charitable",
    "Education / Academia / Training",
    "Health / Medical Services",
    "Heritage / Culture",
    "Social Care / Welfare/ Disability",
    "Sport / Recreation / Leisure",
    "Government / Public Administration",
    "Creative (Arts & Crafts, Theatre, Design, Film/TV/Radio)",
    "Real estate / Housing/ Construction",
}


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    location: Optional[str] = None
    sector: Optional[str] = None
    closing_date: Optional[str] = None
    salary: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _info_value(card: Tag, label: str) -> Optional[str]:
    """Pull the value following a `<strong>LABEL</strong>` inside
    one of the `.item__info > .a` cells.

    The structure is `<strong>Role</strong><br/>BOARD MEMBER` —
    the value lives as a NavigableString sibling after the <br>.
    Iterate the cell's text nodes, skip until past the label,
    return the rest joined.
    """
    info = card.find(class_="item__info")
    if info is None:
        return None
    for cell in info.find_all(class_="a"):
        strong = cell.find("strong")
        if strong is None:
            continue
        if clean_text(strong.get_text(" ", strip=True)).lower() != label.lower():
            continue
        # Reconstruct cell text minus the label
        full = clean_text(cell.get_text(" ", strip=True))
        prefix = clean_text(strong.get_text(" ", strip=True))
        if full.lower().startswith(prefix.lower()):
            return full[len(prefix):].strip() or None
        return full or None
    return None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="item ...">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    # Charity name + location in the header section
    header = card.find(class_="item__header")
    if header:
        title_block = header.find(class_="item__title")
        if title_block:
            h3 = title_block.find("h3")
            if h3:
                role.charity_name = clean_text(h3.get_text(" ", strip=True)) or None
            loc = title_block.find(class_="item__location")
            if loc:
                role.location = clean_text(loc.get_text(" ", strip=True)) or None

    # Field labels in the info block: Sector / Role / Closing Date /
    # Remuneration.
    role.sector = _info_value(card, "Sector")
    role.role_title = _info_value(card, "Role")
    role.closing_date = _info_value(card, "Closing Date")
    role.salary = _info_value(card, "Remuneration")

    # Role URL: prefer the "View Vacancy" link in item__action,
    # fall back to the logo link in item__header.
    action = card.find(class_="item__action")
    href = None
    if action:
        link = action.find("a", href=True)
        if link:
            href = link.get("href")
    if not href:
        logo_link = (header.find("a", href=True) if header else None)
        if logo_link:
            href = logo_link.get("href")
    role.role_url = abs_url(href, WOB_BASE) if href else None

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all role cards from a saved or freshly-fetched HTML."""
    soup = BeautifulSoup(html, "html.parser")
    vacancy_list = soup.find(class_="vacancy-list")
    if vacancy_list is None:
        return []
    roles: list[Role] = []
    # The .vacancy-list contains direct .item children. Use direct
    # children only to avoid matching the same .item nested under a
    # different container.
    for card in vacancy_list.find_all("div", class_="item", recursive=False):
        parsed = parse_card(card)
        if parsed is not None:
            roles.append(parsed)
    return roles


def _extract_pagination_urls(html: str) -> list[str]:
    """Find every `/our-vacancy-board/page/N/` URL in the
    pagination block. Returns absolute URLs, deduped, sorted by
    page number. Same approach as peridot_scraper.py.
    """
    soup = BeautifulSoup(html, "html.parser")
    pag = soup.find(class_="pagination")
    if pag is None:
        return []
    seen: dict[int, str] = {}
    for a in pag.find_all("a", href=True):
        href = a["href"].strip()
        m = re.search(r"/our-vacancy-board/page/(\d+)/", href)
        if m:
            page_num = int(m.group(1))
            seen[page_num] = abs_url(href, WOB_BASE) or href
    return [seen[n] for n in sorted(seen.keys())]


def _is_charity_relevant(role: Role) -> bool:
    """A role is kept if its sector is in the charity bucket
    list. Falls back to trustee-shape title only when sector is
    missing (rare on Women on Boards — they enforce sector
    selection at posting time). Trustee-shape titles are NOT a
    sufficient signal alone here because the WoB taxonomy is
    org-sector, not role-type: every role on the board is titled
    Board Member / Board Chair / Treasurer regardless of whether
    the org is a charity or a private real-estate fund.
    """
    if role.sector:
        return role.sector in _CHARITY_SECTORS
    return _is_trustee_shaped(role.role_title)


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/women_on_boards_trustee_roles.csv."""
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
                # Women on Boards listing cards don't expose time
                # commitment or a description preview — those live
                # on the detail page only. The matcher tolerates
                # nulls here; the semantic ranker fetches the
                # detail page for top candidates anyway.
                "time_commitment": None,
                "closing_date": r.closing_date,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "women_on_boards",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": r.sector,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def _fetch_all_pages() -> tuple[list[Role], int]:
    """Fetch page 1, follow pagination, return (all_roles,
    final_http_status_for_page_1).

    Pagination strategy mirrors peridot_scraper.py: parse page 1,
    extract subsequent page URLs from the pagination block, fetch
    each, parse, concatenate. Light delay between pages to be
    respectful.
    """
    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        return [], status or 0

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_marker = 'class="vacancy-list' in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains vacancy-list class: {has_marker}")

    page1_roles = parse_html(html)
    print(f"    page 1: parsed {len(page1_roles)} role cards")

    next_urls = _extract_pagination_urls(html)
    print(f"    pagination links found: {len(next_urls)}")

    all_roles: list[Role] = list(page1_roles)
    seen_urls = {r.role_url for r in page1_roles if r.role_url}

    for page_url in next_urls:
        time.sleep(0.5)  # Light politeness delay between pages
        print(f"  fetching {page_url}")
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
        kept = [r for r in all_roles if _is_charity_relevant(r)]
        dropped = len(all_roles) - len(kept)
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(kept)} match charity sector or trustee-shape title; "
              f"{dropped} dropped (non-charity, non-trustee).")
        write_csv(kept)
        return 0

    all_roles, _status = _fetch_all_pages()
    if not all_roles:
        print("    No cards parsed across any page — "
              "keeping previous CSV in place.")
        return 3

    kept = [r for r in all_roles if _is_charity_relevant(r)]
    dropped = len(all_roles) - len(kept)
    print(f"\nLive fetch (all pages): {len(all_roles)} unique role cards; "
          f"{len(kept)} match charity sector or trustee-shape title; "
          f"{dropped} dropped.")

    if not kept:
        print("    No relevant cards after filter — "
              "keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
