"""
Scrape trustee/chair roles from Third Sector Jobs
(https://jp.thirdsector.co.uk).

Third Sector has a dedicated category URL `/jobs/trustees-and-chair`
that pre-filters to trustee, chair and board-level roles. No keyword
juggling needed (unlike NCVO). The category does still mix voluntary
trustee positions with paid Chief-Executive hires though, so we apply
the same is_voluntary_role filter we built for NCVO.

Listing card structure (discovered via src/explore_thirdsector.py):

    <div class="product-item job-box [premium-box]">       ← outer card
      <div class="details-columnss">
        <div class="picture">
          <a href="/jobdetail/<id>/<slug>"><img alt="Picture of ..."></a>
        </div>
        <div class="details">
          <h2 class="product-title"><a href="/jobdetail/...">ROLE TITLE</a></h2>
          <ul class="job-info-list">
            <li><p>LOCATION</p></li>
            <li><p>SALARY / "Voluntary/expenses only"</p></li>
            <li><p>TIME COMMITMENT</p></li>
          </ul>
        </div>
      </div>
      <div class="bottom-bar">
        <div class="days-count days-left">N days left</div>
      </div>
    </div>

Listing cards do NOT expose:
- charity name (the image alt says "Picture of <recruiter>" — that's
  the agency posting the role, not necessarily the charity itself,
  so we fetch the detail page for the proper name)
- full description
- structured closing date (we get "N days left" countdown which we
  convert to an absolute date using today + N days)

Run examples:
    python src\\thirdsector_scraper.py --max-pages 1
    python src\\thirdsector_scraper.py
"""

import argparse
import csv
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url, clean_text, is_voluntary_role
from website_scanner import _http_get

THIRDSECTOR_BASE = "https://jp.thirdsector.co.uk"
LISTINGS_URL = f"{THIRDSECTOR_BASE}/jobs/trustees-and-chair"

OUTPUT_PATH = Path("outputs/thirdsector_trustee_roles.csv")

# Match the column order Reach/NCVO use so the unified matcher can read
# all three sources transparently. Two Third-Sector-specific extras
# appended (is_premium for "Top Job" flag, days_left as the raw countdown).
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
    "is_premium",
    "days_left",
]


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
    days_left: Optional[str] = None
    is_premium: bool = False
    # `recruiter_alt` is the "Picture of <name>" alt-text from the
    # logo image. Often the agency rather than the actual charity, but
    # kept as a fallback when the detail page can't be fetched.
    recruiter_alt: Optional[str] = None


_DAYS_LEFT_RE = re.compile(r"(\d+)\s*days?\s*left", re.IGNORECASE)
_PICTURE_OF_RE = re.compile(r"^picture\s+of\s+(.+)$", re.IGNORECASE)

# abs_url, clean_text, is_voluntary_role and the underlying paid-role
# regex now live in src/scraper_utils.py — see imports above.


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one <div class="product-item job-box ..."> card into a Role."""
    role = Role()
    classes = card.get("class") or []
    role.is_premium = "premium-box" in classes

    title_link = card.select_one(".details h2.product-title a")
    if title_link:
        role.role_title = clean_text(title_link.get_text())
        role.role_url = abs_url(title_link.get("href"), THIRDSECTOR_BASE)

    # Logo image alt text — "Picture of <recruiter>". Saved as fallback;
    # primary charity name comes from the detail page.
    img = card.select_one(".picture img")
    if img:
        alt = (img.get("alt") or "").strip()
        m = _PICTURE_OF_RE.match(alt)
        if m:
            role.recruiter_alt = clean_text(m.group(1))

    # The three info <li> items, in order.
    info_items = card.select(".job-info-list li p")
    if len(info_items) > 0:
        role.location = clean_text(info_items[0].get_text())
    if len(info_items) > 1:
        role.salary = clean_text(info_items[1].get_text())
    if len(info_items) > 2:
        role.time_commitment = clean_text(info_items[2].get_text())

    # Days-left countdown → absolute date so the matcher's
    # closing-date filter can use it normally.
    days_el = card.select_one(".days-count.days-left")
    if days_el:
        role.days_left = clean_text(days_el.get_text())
        if role.days_left:
            m = _DAYS_LEFT_RE.search(role.days_left)
            if m:
                days = int(m.group(1))
                future = datetime.now() + timedelta(days=days)
                role.closing_date = future.strftime("%d %B %Y")

    # If the listing card hasn't given us a charity name, use the
    # recruiter alt-text as a fallback (often wrong but better than
    # nothing for the moment).
    if not role.charity_name and role.recruiter_alt:
        role.charity_name = role.recruiter_alt

    if not role.role_title or not role.role_url:
        return None
    return role


def _fetch_role_details(url: str) -> dict:
    """Fetch one role's detail page and pull richer fields the listing
    card doesn't expose: proper charity name, charity profile URL,
    full description, and a more accurate closing date from the
    JSON-LD JobPosting schema.

    Selectors discovered via src/explore_thirdsector_detail.py. The
    Third Sector detail page wraps these as:

        <div class="EmployerName">
          <a href="/company-info/<id>">
            <p>CHARITY NAME</p>
          </a>
        </div>

        <div id="job" class="full-description">
          <p>...full description body...</p>
        </div>

        <script type="application/ld+json">
          { "@type": "JobPosting", "validThrough": "10/05/2026 17:38:00",
            "hiringOrganization": { "name": "..." }, ... }
        </script>

    The page has a SECOND empty JSON-LD block right after the populated
    one — we have to filter that out by checking the parsed @type.

    Returns whatever fields it could find, or {} on any error.
    """
    final_url, status, html, error = _http_get(url)
    if error or not html:
        return {}

    soup = BeautifulSoup(html, "html.parser")
    details: dict = {}

    # Charity name and profile URL from .EmployerName.
    employer_link = soup.select_one(".EmployerName a")
    if employer_link:
        name_p = employer_link.find("p")
        if name_p:
            name = clean_text(name_p.get_text())
            if name:
                details["charity_name"] = name
        href = employer_link.get("href")
        if href:
            details["charity_url"] = abs_url(href, THIRDSECTOR_BASE)

    # Description body. #job is the unique ID; .full-description is the
    # class. Both work; use ID for specificity.
    desc_el = soup.select_one("#job") or soup.select_one(".full-description")
    if desc_el:
        text = " ".join(desc_el.get_text(separator=" ", strip=True).split())
        if len(text) > 100:
            details["description"] = text[:500]

    # JSON-LD — most accurate closing date (validThrough). The block
    # is technically invalid JSON because Third Sector embeds raw
    # newlines inside the description string, so json.loads fails.
    # We regex-extract the specific fields we care about, which is
    # robust against the invalidity.
    for script in soup.find_all("script", type="application/ld+json"):
        content = (script.string or "").strip()
        if not content or "JobPosting" not in content:
            continue

        # validThrough format: "DD/MM/YYYY HH:MM:SS"
        m = re.search(r'"validThrough"\s*:\s*"([^"]+)"', content)
        if m:
            details["closing_date_jsonld"] = m.group(1).split()[0]

        # Charity name from hiringOrganization.name (only if we don't
        # already have it from the EmployerName HTML element).
        if "charity_name" not in details:
            m = re.search(r'"hiringOrganization"\s*:\s*\{[^}]*?"name"\s*:\s*"([^"]+)"', content, re.DOTALL)
            if m:
                details["charity_name"] = clean_text(m.group(1))

        break  # found the populated block, ignore any subsequent empties

    return details


def scrape_listings_page(page: int) -> tuple[list[Role], bool]:
    if page == 0:
        url = LISTINGS_URL
    else:
        url = f"{LISTINGS_URL}?page={page}"

    print(f"  fetching page {page}")
    final_url, status, html, error = _http_get(url)
    if error or not html:
        print(f"    ERROR: {error}")
        return [], False

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("div.product-item.job-box")
    parsed = [parse_card(c) for c in cards]
    parsed = [r for r in parsed if r is not None]

    seen = set()
    deduped: list[Role] = []
    for r in parsed:
        if r.role_url in seen:
            continue
        seen.add(r.role_url)
        deduped.append(r)

    # Pagination check
    next_marker = f"page={page + 1}"
    has_more = any(
        next_marker in (a.get("href") or "")
        for a in soup.find_all("a", href=True)
    )

    print(f"    {len(deduped)} roles parsed; has_more={has_more}")
    return deduped, has_more


def scrape_all(
    max_pages: Optional[int] = None,
    fetch_details: bool = True,
) -> list[Role]:
    seen_urls: set[str] = set()
    roles: list[Role] = []
    rejected_paid = 0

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
            seen_urls.add(role.role_url)
            roles.append(role)

        if not page_roles or not has_more:
            break
        page += 1
        time.sleep(1.0)

    print()
    print("Listings sweep:")
    print(f"  unique voluntary roles kept:    {len(roles)}")
    print(f"  paid roles rejected:            {rejected_paid}")

    # Detail-page enrichment for proper charity name + description + closing date.
    if fetch_details and roles:
        print()
        print(f"Enriching {len(roles)} roles with detail-page data...")
        n_charity = 0
        n_description = 0
        n_closing = 0
        for i, role in enumerate(roles, start=1):
            if not role.role_url:
                continue
            extra = _fetch_role_details(role.role_url)
            if "charity_name" in extra:
                role.charity_name = extra["charity_name"]
                n_charity += 1
            if "charity_url" in extra:
                role.charity_url = extra["charity_url"]
            if "description" in extra:
                role.description = extra["description"]
                n_description += 1
            # Prefer JSON-LD validThrough over the days-left-derived
            # date — it's the actual end-of-listing timestamp.
            if "closing_date_jsonld" in extra:
                role.closing_date = extra["closing_date_jsonld"]
                n_closing += 1
            if i % 5 == 0 or i == len(roles):
                print(f"  enriched {i}/{len(roles)}  "
                      f"(charity={n_charity}, description={n_description}, closing={n_closing})")
            time.sleep(0.5)
        print(f"  done — {n_charity}/{len(roles)} got charity, "
              f"{n_description}/{len(roles)} got description, "
              f"{n_closing}/{len(roles)} got authoritative closing date")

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
                "source": "thirdsector",
                "scraped_at": timestamp,
                "salary": r.salary,
                "is_premium": "yes" if r.is_premium else "no",
                "days_left": r.days_left,
            })


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape Third Sector trustee/chair roles.")
    parser.add_argument(
        "--max-pages", type=int, default=None,
        help="Stop after N pages.",
    )
    parser.add_argument(
        "--no-details", action="store_true",
        help="Skip detail-page enrichment. Faster but no charity name or full description.",
    )
    args = parser.parse_args()

    print("=" * 70)
    print("  THIRD SECTOR TRUSTEE-ROLES SCRAPER")
    print("=" * 70)
    started = time.time()

    roles = scrape_all(max_pages=args.max_pages, fetch_details=not args.no_details)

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
        print(f"    closes: {r.closing_date or 'n/a'}  ({r.days_left or 'n/a'})")
        if r.description:
            print(f"    {r.description[:140]}...")
        print(f"    {r.role_url}")
        print()


if __name__ == "__main__":
    main()
