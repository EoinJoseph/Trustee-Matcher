"""
Scrape trustee + voluntary trustee-shaped roles from ArtsJobs
(https://www.artsjobs.org.uk).

ArtsJobs is a UK arts-sector job board that lists actor / designer /
producer / marketing / fundraising / etc roles alongside trustee
positions. We use the site's own seniority filters to narrow the
fetch to **Trustee (id 88)** and **Voluntary (id 89)** in one URL.

Combined seniority filter is intentional: small charities often
advertise board / chair / treasurer roles in the *volunteer*
section because they're unpaid, and a candidate looking for a
trustee position would still want to see them. To keep the
volunteer subset clean (drop "Communications Support / Volunteer",
"Fundraising Support / Volunteer", etc) we apply a secondary
**trustee-shaped title filter** at parse time.

Listing card structure (discovered via src/explore_artsjobs.py):

    <article class="node job-listing-wrapper js-clickable-card">
      <div class="views-row">
        <div class="listing-copy-wrapper">
          <header class="listing-header">
            <h2><a href="/jobs/search/<id>">ROLE TITLE</a></h2>
            <h3><div class="job__organisation-name">CHARITY</div></h3>
          </header>
          <div class="content">
            <div class="job-details">
              <div class="job-detail">... .job__region ...</div>
              <div class="job-detail">... .job__job-salary-band ...</div>
              <div class="job-detail">... .job__job-closing-date ...</div>
              <div class="job-detail">... .detail_label (time) ...</div>
            </div>
            <p class="published-at">...</p>
            <blockquote class="job__body">DESCRIPTION SNIPPET</blockquote>
          </div>
        </div>
      </div>
    </article>

Run:
    python src\\artsjobs_scraper.py
"""

import argparse
import csv
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url, clean_text, is_voluntary_role
from website_scanner import _http_get

ARTSJOBS_BASE = "https://www.artsjobs.org.uk"

# Trustee (88) + Voluntary (89) seniority filters, no other filters.
LISTINGS_URL = (
    f"{ARTSJOBS_BASE}/jobs/search"
    "?title="
    "&seniority%5B%5D=88"
    "&seniority%5B%5D=89"
    "&part_time=All"
)

OUTPUT_PATH = Path("outputs/artsjobs_trustee_roles.csv")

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
]


# Trustee-shaped title patterns. Roles in the Voluntary seniority
# bucket only pass through if their title matches one of these — that
# drops "Communications Support / Volunteer", "Fundraising Support /
# Volunteer" etc while keeping "Volunteer Treasurer", "Voluntary Chair
# of Trustees", etc.
_TRUSTEE_SHAPED_TITLE_RE = re.compile(
    r"\b("
    r"trustee|trustees|"
    r"chair|chairperson|"
    r"board\s+member|board\s+director|"
    r"non[\s-]?executive|non[\s-]?exec|"
    r"governance|governor|"
    r"treasurer|"
    r"committee\s+member|"
    r"council\s+member|"
    r"audit\s+(?:committee\s+)?members?|"
    r"co[\s-]?opted\s+(?:trustees?|members?|directors?)"
    r")\b",
    re.IGNORECASE,
)


# abs_url, clean_text, is_voluntary_role and the paid-role regex
# now live in src/scraper_utils.py — see imports above.


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    charity_url: Optional[str] = None
    location: Optional[str] = None
    time_commitment: Optional[str] = None
    closing_date: Optional[str] = None
    salary: Optional[str] = None
    description: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    """True if the role title looks like a trustee/board/chair role.

    Used as a secondary filter on the volunteer subset to drop
    non-trustee voluntary roles (Communications Support, Fundraising
    Support etc) while keeping trustee-shaped voluntary roles like
    "Volunteer Treasurer" or "Voluntary Chair of Trustees".
    """
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one <article class='job-listing-wrapper'> card into a Role."""
    role = Role()

    title_link = card.select_one("header.listing-header h2 a")
    if title_link:
        role.role_title = clean_text(title_link.get_text())
        role.role_url = abs_url(title_link.get("href"), ARTSJOBS_BASE)

    org = card.select_one(".job__organisation-name")
    if org:
        role.charity_name = clean_text(org.get_text())

    region = card.select_one(".job__region")
    if region:
        role.location = clean_text(region.get_text())

    salary = card.select_one(".job__job-salary-band")
    if salary:
        role.salary = clean_text(salary.get_text())

    closing = card.select_one(".job__job-closing-date")
    if closing:
        role.closing_date = clean_text(closing.get_text())

    # Time commitment lives in a <span class="detail_label"> inside
    # the time-icon job-detail block. Multiple detail_labels could
    # exist; pick the one whose preceding sibling icon is the clock
    # (`ri-time-fill`). Fallback: first detail_label.
    time_label = None
    for icon in card.select(".job-detail i.ri-time-fill"):
        # Walk to the parent .job-detail and find detail_label inside
        parent = icon.parent
        if parent:
            label = parent.select_one(".detail_label")
            if label:
                time_label = label
                break
    if not time_label:
        time_label = card.select_one(".detail_label")
    if time_label:
        role.time_commitment = clean_text(time_label.get_text())

    body = card.select_one("blockquote.job__body")
    if body:
        text = " ".join(body.get_text(separator=" ", strip=True).split())
        if text:
            role.description = text[:500]

    if not role.role_title or not role.role_url:
        return None
    return role


def scrape_listings_page(page: int) -> tuple[list[Role], bool]:
    if page == 0:
        url = LISTINGS_URL
    else:
        url = f"{LISTINGS_URL}&page={page}"

    print(f"  fetching page {page}")
    final_url, status, html, error = _http_get(url)
    if error or not html:
        print(f"    ERROR: {error}")
        return [], False

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("article.job-listing-wrapper")
    parsed = [parse_card(c) for c in cards]
    parsed = [r for r in parsed if r is not None]

    seen = set()
    deduped: list[Role] = []
    for r in parsed:
        if r.role_url in seen:
            continue
        seen.add(r.role_url)
        deduped.append(r)

    next_marker = f"page={page + 1}"
    has_more = any(
        next_marker in (a.get("href") or "")
        for a in soup.find_all("a", href=True)
    )

    print(f"    {len(deduped)} roles parsed; has_more={has_more}")
    return deduped, has_more


def scrape_all(max_pages: Optional[int] = None) -> list[Role]:
    seen_urls: set[str] = set()
    roles: list[Role] = []
    rejected_paid = 0
    rejected_non_trustee_shape = 0

    page = 0
    while True:
        if max_pages is not None and page >= max_pages:
            print(f"  hit max_pages={max_pages}, stopping.")
            break
        page_roles, has_more = scrape_listings_page(page)

        for role in page_roles:
            if not role.role_url or role.role_url in seen_urls:
                continue
            if not is_voluntary_role(role.salary):
                rejected_paid += 1
                continue
            if not _is_trustee_shaped(role.role_title):
                rejected_non_trustee_shape += 1
                continue
            seen_urls.add(role.role_url)
            roles.append(role)

        if not page_roles or not has_more:
            break
        page += 1
        time.sleep(1.0)

    print()
    print("Listings sweep:")
    print(f"  unique trustee-shaped voluntary roles kept:  {len(roles)}")
    print(f"  paid roles rejected:                         {rejected_paid}")
    print(f"  non-trustee-shape volunteer roles rejected:  {rejected_non_trustee_shape}")

    return roles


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
                "time_commitment": r.time_commitment,
                "closing_date": r.closing_date,
                "description": r.description,
                "role_url": r.role_url,
                "charity_url": r.charity_url,
                "source": "artsjobs",
                "scraped_at": timestamp,
                "salary": r.salary,
            })


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape ArtsJobs trustee + voluntary trustee-shaped roles.")
    parser.add_argument("--max-pages", type=int, default=None,
                        help="Stop after N pages.")
    args = parser.parse_args()

    print("=" * 70)
    print("  ARTSJOBS TRUSTEE-ROLES SCRAPER")
    print("=" * 70)
    started = time.time()

    roles = scrape_all(max_pages=args.max_pages)

    elapsed = time.time() - started
    write_csv(roles)

    print()
    print("=" * 70)
    print(f"  Done in {elapsed:.1f}s — {len(roles)} roles → {OUTPUT_PATH}")
    print("=" * 70)
    print()
    print("First three roles parsed:")
    for r in roles[:3]:
        print(f"  - {r.role_title}  /  {r.charity_name or 'n/a'}")
        print(f"    {r.location or 'n/a'}  |  {r.salary or 'n/a'}  |  {r.time_commitment or 'n/a'}")
        print(f"    closes: {r.closing_date or 'n/a'}")
        if r.description:
            print(f"    {r.description[:140]}...")
        print(f"    {r.role_url}")
        print()


if __name__ == "__main__":
    main()
