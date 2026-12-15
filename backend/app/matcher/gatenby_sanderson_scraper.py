"""
Scrape chair / trustee / NED / board roles from GatenbySanderson's job
search (https://www.gatenbysanderson.com/job-search/). Added 1 Dec 2026.

Why: GatenbySanderson is one of the UK's largest public and not-for-
profit search firms (700+ executive, chair, non-executive and trustee
appointments a year). On the day it was added, 16 of its 59 live roles
were board roles: charity trustees and chairs (Gordon Moody, The Bell
Foundation, Church of England), NHS trust chairs and NEDs, and
housing-association boards.

Page structure: one server-rendered page holds every live role (the
site pages through them client-side, so some cards carry
`style="display: none"`; we read them all):

    <article class="search-results__item job-result-item">
      <h2 class="search-results__job-title"><a href="/job/GSe132776/...">Title</a></h2>
      <ul class="search-results__job-info">
        <li class="results-client-name">Organisation</li>
        <li class="results-job-location">Location</li>
        <li class="results-salary">Unremunerated</li>
        <li class="results-ref-code">Closing date: Monday 4th January 2027</li>
        <li class="results-ref-code">Ref: GSe132776</li>
      </ul>
      <p class="search-results__job-desc">Teaser...</p>
    </article>

Links point either at gatenbysanderson.com/job/... or at a client
microsite (*.gs-attract.com); both are kept as the role URL, and the
matcher's advert reader opens them for the full text.

Only board-shaped titles are kept (the rest are paid executive hires).
Paid NEDs are kept; the scorer weighs remuneration against the brief.

Fixture: backend/tests/fixtures/gatenby_sanderson_2026_12.html

    python backend/app/matcher/gatenby_sanderson_scraper.py
    python backend/app/matcher/gatenby_sanderson_scraper.py --fixture path.html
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

GS_BASE = "https://www.gatenbysanderson.com"
LISTINGS_URL = f"{GS_BASE}/job-search/"

_ROOT = Path(__file__).resolve().parent.parent.parent.parent
OUTPUT_PATH = _ROOT / "outputs" / "gatenby_sanderson_trustee_roles.csv"
_RESPONSE_DUMP_PATH = _ROOT / "outputs" / "gatenby_sanderson_response_dump.html"

OUTPUT_FIELDS = [
    "role_title", "charity_name", "location", "time_commitment", "closing_date",
    "description", "role_url", "charity_url", "source", "scraped_at", "salary", "sector",
]

_BOARD_TITLE_RE = re.compile(
    r"\b("
    r"trustees?|chairs?|chairperson|vice[\s-]?chair|"
    r"board\s+members?|board\s+directors?|"
    r"non[\s-]?executive|non[\s-]?exec|neds?|"
    r"governors?|treasurer|"
    r"council\s+members?|independent\s+members?|lay\s+members?|"
    r"(?:sub[\s-]?)?committee\s+members?"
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


def is_board_role(title: Optional[str]) -> bool:
    return bool(title and _BOARD_TITLE_RE.search(title))


def _text(el: Optional[Tag]) -> Optional[str]:
    return (clean_text(el.get_text(" ", strip=True)) or None) if el is not None else None


def parse_card(article: Tag) -> Optional[Role]:
    link = article.select_one("h2 a")
    if link is None:
        return None
    role = Role(
        role_title=_text(link),
        role_url=abs_url(link.get("href", ""), GS_BASE),
        charity_name=_text(article.find(class_="results-client-name")),
        location=_text(article.find(class_="results-job-location")),
        salary=_text(article.find(class_="results-salary")),
        description=_text(article.find(class_="search-results__job-desc")),
    )
    for li in article.find_all(class_="results-ref-code"):
        txt = _text(li) or ""
        m = re.match(r"closing date\s*:?\s*(.+)", txt, flags=re.IGNORECASE)
        if m:
            # "Monday 4th January 2027" -> "4 January 2027"
            date = re.sub(r"^[A-Za-z]+day\s+", "", m.group(1).strip())
            role.closing_date = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", date)
    return role


def parse_html(html: str) -> list[Role]:
    """Every card on the page (board and executive). Filter with is_board_role."""
    soup = BeautifulSoup(html, "html.parser")
    roles = [parse_card(a) for a in soup.find_all("article", class_="job-result-item")]
    seen: set[str] = set()
    out = []
    for r in roles:
        if r is None or not r.role_url or r.role_url in seen:
            continue
        seen.add(r.role_url)
        out.append(r)
    return out


def write_csv(roles: list[Role]) -> None:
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
                "source": "gatenby_sanderson",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """0 = written (fixture or live), 2 = fetch failed, 3 = page not recognised."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=None)
    args = parser.parse_args()

    if args.fixture:
        cards = parse_html(args.fixture.read_text(encoding="utf-8"))
        write_csv([r for r in cards if is_board_role(r.role_title)])
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2
    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    cards = parse_html(html)
    board = [r for r in cards if is_board_role(r.role_title)]
    print(f"    HTTP {status}, {len(html):,} bytes: {len(cards)} roles, {len(board)} board roles")
    if not cards:
        print("    No job cards found - the page layout changed. Keeping previous CSV.")
        return 3
    write_csv(board)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
