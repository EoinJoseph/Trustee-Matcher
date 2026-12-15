"""
Scrape Non-Executive Director / Chair roles from NHS England's
non-executive opportunities portal
(https://www.england.nhs.uk/non-executive-opportunities/).

Why this scraper exists:
    NHS Foundation Trusts and Integrated Care Boards (ICBs) recruit
    Non-Executive Directors via NHS England's central public-
    appointments channel. These postings are senior-board-shape
    governance roles (substantively the same as charity trustee
    roles in terms of time commitment, fiduciary duty, and skill
    profile) but they live OUTSIDE the broader cross-sector
    apply-for-public-appointment.service.gov.uk service that
    gov_appointments_scraper.py already covers.

    Why complementary, not duplicative:
    - apply-for-public-appointment lists NDPB / ALB / regulator
      appointments (Local Audit Office, Arts Council, etc.)
    - This page lists NHS Provider Trust + NHS ICB NEDs (Cambridge
      University Hospitals NHS FT, Devon Partnership NHS Trust,
      South Yorkshire ICB, etc.)
    The two sources have essentially zero overlap.

    Volume: typically 10-15 currently-open NED + chair appointments,
    each with multi-week deadlines. Single biggest healthcare-
    governance source available.

    Jane Doe (the researcher) explicitly flagged healthcare governance
    as an under-covered niche when she looked at candidates with
    NHS experience.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/nhs_ned.html`):

NHS England runs on WordPress with semantic `<article class="post">`
nodes:

    <article class="post group">
      <header>
        <h2>
          <a href="https://www.england.nhs.uk/non-executive-opportunities/2026/05/22/..../">
            The Princess Alexandra Hospital NHS Trust, Non-executive Director x2
          </a>
        </h2>
        <div class="entry-meta group">
          <time class="post-meta" datetime="2026-05-22">22 May 2026</time>
          <ul class="topics">
            <li><a rel="tag">Public appointments</a></li>
          </ul>
        </div>
      </header>
      <div class="rich-text">
        <p>There are vacancies for two Non-executive Directors (NEDs) at...</p>
      </div>
    </article>

The role title pattern is "<NHS Trust Name>, <Role Title>" — comma
separated. We split on the last comma to extract the trust name as
charity_name and the role itself as role_title.

Pagination:
    The /category/public-appointments/ archive paginates 10 per
    page, with /page/N/ URLs. Currently fits in 1-2 pages. We
    follow the "Next" link until exhausted (capped at 5 pages as a
    safety net against runaway loops).

Filtering:
    NHS NED roles don't always include "trustee" in the title.
    We use a trustee-shape regex extended with "non-executive
    director / NED / chair" (already covered by the standard set).
    One stub entry ("NExT Director scheme - supporting tomorrow's
    non-executives") is an evergreen scheme description, not a
    current vacancy — we filter it out by looking for the "x N" /
    "Non-executive Director" / "Chair" pattern in the title.

Output is `outputs/nhs_ned_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/nhs_ned_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/nhs_ned_scraper.py \\
        --fixture outputs/exec_search_html_samples/nhs_ned.html
"""

from __future__ import annotations

import argparse
import csv
import html as _html
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import clean_text
from website_scanner import _http_get

NHS_BASE = "https://www.england.nhs.uk"
LISTINGS_URL = f"{NHS_BASE}/non-executive-opportunities/category/public-appointments/"

# The same category as an RSS feed (latest 8 posts, no paging). Used as
# a fallback since 3 Nov 2026: from Fly, the HTML listing came back
# 2xx with an empty body ("ERROR: None"), while the feed is served
# separately by WordPress and is light to fetch.
FEED_URL = f"{LISTINGS_URL}feed/"

# Fuller browser header set for the HTML listing (CloudFront in front).
_BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}

# Some NHS WordPress pages enforce a basic UA check. Use a browser
# UA defensively — the default TrusteesUnlimitedMatcher/0.1 UA
# worked in testing but the cost of being defensive here is trivial.
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

# Cap pagination so a server-side bug doesn't loop us forever.
# 5 pages = 50 archive entries, which is well beyond the typical
# 10-15 currently-open NED count.
_MAX_PAGES = 5

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/nhs_ned_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/nhs_ned_response_dump.html"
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

# Role titles on NHS England NED postings are reliably one of:
# "Non-executive Director", "Chair", "Audit Committee Chair",
# "Non-executive Director and Audit Committee Chair", etc.
# Our shared shape regex catches them all. We do not need
# trustees? variants here but include them for consistency.
_TRUSTEE_SHAPED_TITLE_RE = re.compile(
    r"\b("
    r"trustees?|"
    r"chairs?|chairperson|"
    r"board\s+members?|board\s+directors?|"
    r"non[\s-]?executive|non[\s-]?exec|ned|"
    r"governors?|"
    r"council\s+members?|"
    r"committee\s+members?|"
    r"audit\s+(?:committee\s+)?(?:members?|chairs?)|"
    r"co[\s-]?opted\s+(?:trustees?|members?|directors?)"
    r")\b",
    re.IGNORECASE,
)

# The NExT Director scheme is an evergreen onboarding programme,
# not a vacancy. Reject any title that looks like a scheme/programme.
_SCHEME_TITLE_RE = re.compile(
    r"\b(scheme|programme|supporting\s+tomorrow)",
    re.IGNORECASE,
)


@dataclass
class Role:
    role_title: Optional[str] = None
    role_url: Optional[str] = None
    charity_name: Optional[str] = None
    posted_date: Optional[str] = None
    description: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _looks_like_scheme(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_SCHEME_TITLE_RE.search(title))


def _split_org_and_role(full_title: str) -> tuple[Optional[str], Optional[str]]:
    """Split "<Trust Name>, <Role Title>" on the last comma.

    Examples:
    - "Cambridge University Hospitals NHS Foundation Trust, Non-executive Director x2"
        → ("Cambridge University Hospitals NHS Foundation Trust",
           "Non-executive Director x2")
    - "South Yorkshire Integrated Care Board (ICB), Chair"
        → ("South Yorkshire Integrated Care Board (ICB)", "Chair")

    Falls back to (None, full_title) when there's no comma — the
    matcher's evaluator still uses the full title as a fallback.
    """
    if "," not in full_title:
        return None, full_title
    org_part, _, role_part = full_title.rpartition(",")
    org = org_part.strip() or None
    role = role_part.strip() or None
    return org, role


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<article class="post">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    h2 = card.find("h2")
    if h2:
        link = h2.find("a", href=True)
        if link:
            href = link.get("href", "").strip()
            if href:
                # Already absolute on NHS England.
                role.role_url = href if href.startswith("http") else f"{NHS_BASE}{href}"
            full_title = clean_text(link.get_text(" ", strip=True))
            if full_title:
                org, role_title = _split_org_and_role(full_title)
                role.charity_name = org
                # Keep the FULL title (org + role) in role_title for
                # trustee-shape regex matching downstream, with the
                # org separately populated in charity_name. The
                # matcher's evaluator reads both.
                role.role_title = role_title or full_title

    # Posted date — useful as a soft "freshness" signal even though
    # NHS England doesn't publish closing dates on the listing
    # cards (those live on the detail page).
    time_tag = card.find("time")
    if time_tag and time_tag.get("datetime"):
        role.posted_date = time_tag.get("datetime")

    # Description preview from the rich-text block.
    desc = card.find("div", class_="rich-text")
    if desc:
        role.description = clean_text(desc.get_text(" ", strip=True)) or None

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all `article.post` nodes from a saved or freshly-fetched
    HTML string.
    """
    soup = BeautifulSoup(html, "html.parser")
    articles = soup.find_all("article", class_="post")
    parsed = [parse_card(a) for a in articles]
    return [r for r in parsed if r is not None]


_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.DOTALL)


def _tag(block: str, name: str) -> Optional[str]:
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, re.DOTALL)
    if not m:
        return None
    text = m.group(1).strip()
    if text.startswith("<![CDATA[") and text.endswith("]]>"):
        text = text[9:-3]
    text = re.sub(r"<[^>]+>", " ", text)
    return clean_text(_html.unescape(text)) or None


def parse_feed(xml: str) -> list[Role]:
    """Parse the category RSS feed into Roles (same fields as the HTML)."""
    roles: list[Role] = []
    for block in _ITEM_RE.findall(xml or ""):
        title = _tag(block, "title")
        link = _tag(block, "link")
        if not title and not link:
            continue
        role = Role()
        role.role_url = link
        if title:
            org, role_title = _split_org_and_role(title)
            role.charity_name = org
            role.role_title = role_title or title
        pub = _tag(block, "pubDate")
        if pub:
            try:
                from email.utils import parsedate_to_datetime

                role.posted_date = parsedate_to_datetime(pub).date().isoformat()
            except (TypeError, ValueError):
                role.posted_date = None
        role.description = _tag(block, "description")
        roles.append(role)
    return roles


def _extract_next_page_url(html: str) -> Optional[str]:
    """Find the WordPress pagination "Next" link if present.

    NHS England renders pagination as `/.../page/N/` URLs. Returns
    None when this is the last page.
    """
    soup = BeautifulSoup(html, "html.parser")
    # Look for the "Next" link in the nav-links / page-navigation area.
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        text = a.get_text(" ", strip=True).lower()
        if (text == "next" or "next" in text.split()) and "/page/" in href:
            return href
    return None


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/nhs_ned_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                "charity_name": r.charity_name,
                # NHS Foundation Trusts and ICBs are inherently regional
                # but the listing cards don't carry a Location field.
                # Left None; the matcher's evaluator can extract the
                # region from the trust name (which usually includes
                # it — "Sheffield Teaching Hospitals", etc.).
                "location": None,
                "time_commitment": None,
                "closing_date": None,
                "description": r.description,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "nhs_ned",
                "scraped_at": timestamp,
                "salary": None,
                "sector": "NHS / Healthcare",
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def _fetch_all_pages() -> tuple[list[Role], int]:
    """Fetch page 1, follow pagination, return (all_roles, status)."""
    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(
        LISTINGS_URL, user_agent=_BROWSER_UA, extra_headers=_BROWSER_HEADERS,
    )
    if error or not html or "<article" not in html:
        reason = error or f"HTTP {status}, {len(html or '')} bytes, no listings in page"
        print(f"    listing page unusable ({reason}); trying RSS feed {FEED_URL}")
        _, feed_status, feed, feed_error = _http_get(
            FEED_URL, user_agent=_BROWSER_UA,
        )
        if feed_error or not feed:
            print(f"    ERROR: listing page: {reason}; feed: "
                  f"{feed_error or f'HTTP {feed_status}, empty body'}")
            return [], status or 0
        roles = parse_feed(feed)
        print(f"    RSS feed: parsed {len(roles)} items")
        return roles, feed_status or 0

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")

    all_roles = parse_html(html)
    print(f"    page 1: parsed {len(all_roles)} role cards")

    seen_urls = {r.role_url for r in all_roles if r.role_url}
    next_url = _extract_next_page_url(html)
    page_n = 1

    while next_url and page_n < _MAX_PAGES:
        page_n += 1
        time.sleep(0.5)
        print(f"  fetching page {page_n}: {next_url[:120]}")
        _, page_status, page_html, page_error = _http_get(
            next_url, user_agent=_BROWSER_UA,
        )
        if page_error or not page_html:
            print(f"    ERROR on page {page_n}: {page_error}")
            break
        page_roles = parse_html(page_html)
        new_count = 0
        for r in page_roles:
            if r.role_url and r.role_url not in seen_urls:
                seen_urls.add(r.role_url)
                all_roles.append(r)
                new_count += 1
        print(f"    HTTP {page_status}: parsed {len(page_roles)} cards, "
              f"{new_count} new after dedup")
        if new_count == 0:
            break
        next_url = _extract_next_page_url(page_html)

    return all_roles, status


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=1 keepable card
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
        kept = [
            r for r in all_roles
            if _is_trustee_shaped(r.role_title)
            and not _looks_like_scheme(r.role_title)
        ]
        print(f"Parsed {len(all_roles)} articles from fixture; "
              f"{len(kept)} kept after trustee-shape + scheme filters.")
        write_csv(kept)
        return 0

    all_roles, _status = _fetch_all_pages()
    if not all_roles:
        print("    No cards parsed - keeping previous CSV in place.")
        return 3

    kept = [
        r for r in all_roles
        if _is_trustee_shaped(r.role_title)
        and not _looks_like_scheme(r.role_title)
    ]
    dropped = len(all_roles) - len(kept)
    print(f"\nLive fetch (all pages): {len(all_roles)} articles; "
          f"{len(kept)} kept, {dropped} dropped (non-trustee-shape "
          f"or scheme/programme stub).")

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
