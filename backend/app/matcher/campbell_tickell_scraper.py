"""
Scrape trustee / chair / NED / board roles from Campbell Tickell's
live jobs page (https://www.campbelltickell.com/jobs-recruitment/live-jobs/).

Why this scraper exists:
    Campbell Tickell is a UK consultancy/recruitment firm focused
    on the charity, housing, and health sectors. Their live jobs
    page mixes paid hires (CEO, Director of Finance, etc.) with
    non-executive / board appointments. We filter to trustee-shape
    titles + Non-Executive job-type.

    Volume is typically low (2-5 board-shaped roles among
    ~5-15 total live vacancies) but the focus is senior:
    housing-association chairs, charity board chairs, etc.
    Exactly the senior-NGO board space TU researchers care about.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/campbell_tickell.html`):

Campbell Tickell uses Visual Composer's grid layout with ACF
custom fields. Each role is a `.vc_grid-item-mini` containing:

    <div class="vc_grid-item-mini">
      <div class="vc_gitem-zone vc_gitem-zone-a">
        <a class="vc_gitem-link" href=".../ct-current-vacancies/<slug>/" title="..."/>
        <img class="vc_gitem-zone-img" alt="..."/>
      </div>
      <div class="vc_gitem-zone vc_gitem-zone-c">
        <div class="vc_custom_heading">
          <p>
            <a href=".../ct-current-vacancies/<slug>/" title="...">ROLE TITLE</a>
          </p>
        </div>
        <div class="vc_gitem-acf company ...">CHARITY NAME</div>
        <div class="vc_gitem-acf type ...">Permanent | Non-Executive | etc</div>
        <div class="vc_gitem-acf location ...">LOCATION</div>
        <div class="vc_gitem-acf salary ...">£X pa</div>
      </div>
    </div>

Filter: keep cards where the job type is "Non-Executive" OR the
title matches the trustee-shape regex. The CT taxonomy uses
"Non-Executive" specifically for board-level roles, so type-based
filtering is the most reliable signal here — title regex is the
fallback for any edge cases.

Output is `outputs/campbell_tickell_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/campbell_tickell_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/campbell_tickell_scraper.py \\
        --fixture outputs/exec_search_html_samples/campbell_tickell.html
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url, clean_text
from website_scanner import USER_AGENT, _http_get

CAMPBELL_BASE = "https://www.campbelltickell.com"
LISTINGS_URL = f"{CAMPBELL_BASE}/jobs-recruitment/live-jobs/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/campbell_tickell_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/campbell_tickell_response_dump.html"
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

# Trustee-shape title regex used as a fallback when the job_type ACF
# field isn't explicitly "Non-Executive".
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
    job_type: Optional[str] = None
    salary: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _acf_value(card: Tag, field_name: str) -> Optional[str]:
    """Pull the text of a `<div class="vc_gitem-acf <field_name> ...">`
    inside the card. ACF custom fields use a stable class name (the
    suffix `field_XXXXXX` is an ACF UUID we ignore).
    """
    div = card.find(
        "div",
        class_=lambda c: bool(c) and "vc_gitem-acf" in c and field_name in c,
    )
    if div is None:
        return None
    text = clean_text(div.get_text(" ", strip=True))
    return text or None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="vc_grid-item-mini">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    # Title + URL: the `.vc_custom_heading` block contains the
    # post-title anchor.
    heading = card.find(class_="vc_custom_heading")
    if heading:
        link = heading.find("a", href=True)
        if link:
            role.role_url = abs_url(link.get("href"), CAMPBELL_BASE)
            role.role_title = clean_text(link.get_text(" ", strip=True)) or None
    # Fall back to the title attribute on the zone-A anchor if the
    # custom heading is empty.
    if not role.role_title:
        zone_link = card.find("a", class_="vc-zone-link")
        if zone_link:
            role.role_title = clean_text(zone_link.get("title", "")) or None
            if not role.role_url and zone_link.get("href"):
                role.role_url = abs_url(zone_link.get("href"), CAMPBELL_BASE)

    role.charity_name = _acf_value(card, "company")
    role.job_type = _acf_value(card, "type")
    role.location = _acf_value(card, "location")
    role.salary = _acf_value(card, "salary")

    if not role.role_title and not role.role_url:
        return None
    return role


def _is_board_role(role: Role) -> bool:
    """Trustee-relevant if job_type is "Non-Executive" OR title is
    trustee-shape. Either signal is sufficient.
    """
    if role.job_type and "non-executive" in role.job_type.lower():
        return True
    if role.job_type and "non executive" in role.job_type.lower():
        return True
    return _is_trustee_shaped(role.role_title)


def parse_html(html: str) -> list[Role]:
    """Parse all role grid items from the listings page."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("div", class_="vc_grid-item-mini")
    parsed = [parse_card(c) for c in cards]
    # De-dup by role_url (vc_grid sometimes renders mobile+desktop
    # duplicates).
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


def _grid_ajax_html(page_html: str) -> Optional[str]:
    """Fetch the job grid via WPBakery's admin-ajax endpoint.

    Found 3 Nov 2026: Campbell Tickell's live-jobs page no longer
    server-renders the `vc_grid-item-mini` cards. The page ships an
    empty grid container carrying `data-vc-grid-settings` and
    `data-vc-public-nonce`, and the browser POSTs those to
    `/wp-admin/admin-ajax.php` to get the cards. We do the same
    POST. The response is an HTML fragment that `parse_html` reads
    unchanged. Returns None if the page has no grid settings or the
    POST fails.
    """
    import httpx

    soup = BeautifulSoup(page_html, "html.parser")
    grid = soup.find(attrs={"data-vc-grid-settings": True})
    if grid is None:
        return None
    try:
        settings = json.loads(grid["data-vc-grid-settings"])
    except (ValueError, KeyError):
        return None
    form = {
        "action": "vc_get_vc_grid_data",
        "vc_action": "vc_get_vc_grid_data",
        "tag": settings.get("tag", "vc_basic_grid"),
        "data[visible_pages]": "5",
        "vc_post_id": grid.get("data-vc-post-id") or str(settings.get("page_id", "")),
        "_vcnonce": grid.get("data-vc-public-nonce") or "",
    }
    for key in ("page_id", "style", "action", "shortcode_id", "items_per_page", "tag"):
        if key in settings:
            form[f"data[{key}]"] = str(settings[key])
    try:
        resp = httpx.post(
            f"{CAMPBELL_BASE}/wp-admin/admin-ajax.php",
            data=form,
            headers={"User-Agent": USER_AGENT, "Referer": LISTINGS_URL},
            timeout=30.0,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        print(f"    grid ajax ERROR: {exc}")
        return None
    if resp.status_code != 200:
        print(f"    grid ajax HTTP {resp.status_code}")
        return None
    return resp.text


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/campbell_tickell_trustee_roles.csv."""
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
                "time_commitment": r.job_type,
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "campbell_tickell",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": None,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=0 cards
        2 — live fetch failed
        3 — live fetch returned 200 but parsed 0 grid items at all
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
        kept = [r for r in all_roles if _is_board_role(r)]
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(kept)} trustee/board-shape "
              f"(by Non-Executive type or trustee-shape title).")
        write_csv(kept)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2

    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_marker = "vc_grid-item-mini" in html
    print(f"    HTTP {status}, {len(html):,} bytes, final URL: {final_url}")
    print(f"    contains vc_grid-item-mini class: {has_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    all_roles = parse_html(html)
    if not all_roles:
        print("    no server-rendered cards; fetching grid via admin-ajax")
        ajax_html = _grid_ajax_html(html)
        if ajax_html:
            all_roles = parse_html(ajax_html)
    kept = [r for r in all_roles if _is_board_role(r)]
    print(f"\nLive fetch: {len(all_roles)} cards parsed; "
          f"{len(kept)} trustee/board-shape kept.")

    if len(all_roles) == 0:
        print("    Page parsed 0 cards - this is a scraper failure; "
              "keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
