"""
Scrape charity board roles from ICAEW Volunteers
(https://volunteer.icaew.com/jobs/board-trustees/unremunerated/charity-ngo/).
Added 1 Dec 2026.

Why: ICAEW (the chartered accountants' institute) runs a volunteering
board where charities advertise unpaid trustee, treasurer and finance
trustee roles: about 21-38 at a time, mostly small and medium
charities, and exactly what finance candidates are matched to.

Platform: Madgex, the same job-board software as Guardian Jobs and
Charity Job Finder, which refuse cloud-server IPs. Expect HTTP 403 from
Fly until SCRAPER_PROXY_URL is set (website_scanner.proxy_for routes
volunteer.icaew.com through it). Cards follow Madgex's standard shape:

    <li class="lister__item" id="item-6618701">
      <h3 class="lister__header"><a href="/job/6618701/treasurer/"><span>Treasurer</span></a></h3>
      <ul class="lister__meta">
        <li class="lister__meta-item--location">London (Greater) (GB)</li>
        <li class="lister__meta-item--salary">voluntary</li>
        <li class="lister__meta-item--recruiter">Positively UK</li>
      </ul>
      <p class="lister__description">Teaser...</p>
    </li>

Listings carry no closing date; the matcher's advert reader opens each
role page and picks it up there. Pages are /<filter>/2/, /3/ ... (20
per page).

Fixture: backend/tests/fixtures/icaew_volunteer_2026_12.html
"""

from __future__ import annotations

import argparse
import csv
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url, clean_text
from website_scanner import _http_get

ICAEW_BASE = "https://volunteer.icaew.com"
LISTINGS_URL = f"{ICAEW_BASE}/jobs/board-trustees/unremunerated/charity-ngo/"
MAX_PAGES = 4

_ROOT = Path(__file__).resolve().parent.parent.parent.parent
OUTPUT_PATH = _ROOT / "outputs" / "icaew_volunteer_trustee_roles.csv"
_RESPONSE_DUMP_PATH = _ROOT / "outputs" / "icaew_volunteer_response_dump.html"

OUTPUT_FIELDS = [
    "role_title", "charity_name", "location", "time_commitment", "closing_date",
    "description", "role_url", "charity_url", "source", "scraped_at", "salary", "sector",
]


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    location: Optional[str] = None
    salary: Optional[str] = None
    description: Optional[str] = None


def _meta(card: Tag, kind: str) -> Optional[str]:
    el = card.find(class_=f"lister__meta-item--{kind}")
    return (clean_text(el.get_text(" ", strip=True)) or None) if el else None


def parse_card(card: Tag) -> Optional[Role]:
    link = card.select_one("h3.lister__header a[href]")
    if link is None:
        return None
    span = link.find("span")
    title = clean_text((span or link).get_text(" ", strip=True)) or None
    desc = card.find(class_="lister__description")
    return Role(
        role_title=title,
        role_url=abs_url(link.get("href", "").strip(), ICAEW_BASE),
        charity_name=_meta(card, "recruiter"),
        location=_meta(card, "location"),
        salary=_meta(card, "salary"),
        description=(clean_text(desc.get_text(" ", strip=True)) or None) if desc else None,
    )


def parse_html(html: str) -> list[Role]:
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for li in soup.find_all("li", class_="lister__item"):
        r = parse_card(li)
        if r and r.role_url and r.role_url not in seen:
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
                "role_title": r.role_title, "charity_name": r.charity_name, "location": r.location,
                "time_commitment": None, "closing_date": None, "description": r.description,
                "role_url": r.role_url, "charity_url": None, "source": "icaew_volunteer",
                "scraped_at": timestamp, "salary": r.salary, "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """0 = written, 2 = fetch failed (e.g. 403 without the proxy), 3 = page not recognised."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=None)
    args = parser.parse_args()
    if args.fixture:
        write_csv(parse_html(args.fixture.read_text(encoding="utf-8")))
        return 0

    roles: list[Role] = []
    seen: set[str] = set()
    for page in range(1, MAX_PAGES + 1):
        url = LISTINGS_URL if page == 1 else f"{LISTINGS_URL}{page}/"
        print(f"  fetching {url}")
        final_url, status, html, error = _http_get(url)
        if error or not html:
            print(f"    ERROR: {error}")
            if page == 1:
                print("    (keeping previous CSV in place - non-zero exit)")
                return 2
            break
        if page == 1:
            _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
            _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
        page_roles = [r for r in parse_html(html) if r.role_url not in seen]
        print(f"    HTTP {status}, {len(html):,} bytes: {len(page_roles)} new role(s)")
        if page == 1 and not page_roles and "lister__item" not in html:
            print("    No Madgex cards - the page changed or we were served a block page.")
            return 3
        if not page_roles:
            break
        for r in page_roles:
            seen.add(r.role_url)
            roles.append(r)
        if len(page_roles) < 20:
            break
    write_csv(roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
