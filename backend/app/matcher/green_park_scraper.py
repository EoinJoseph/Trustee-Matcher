"""
Scrape trustee / chair / NED roles from Green Park's job-search page.

Why this scraper exists:
    Green Park is a UK exec-search consultancy with CEO / Board /
    Trustee practice. Their public /job-search/ page embeds an
    iframe pointing at loxo.co/green-park, a job-board platform
    used by many UK exec-search firms.

    Like Odgers (which uses a separate iframe-hosted opportunities
    board on its own subdomain), we scrape the iframe URL directly
    rather than the wrapper page. Server-rendered `.jobs-listing-
    card` containers, no JS-rendering needed.

    Volume: typically ~30-40 total live roles across all Green Park
    practices, of which ~10-15 are trustee/board-shape (the rest
    being paid CEO / Director hires across various sectors).
    Strict trustee-shape filter applied.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/green_park_loxo.html`):

    <div class="jobs-listing-card">
      <div class="data-cell">
        <a class="job-title" href="/job/<id>">
          BookTrust - Head of Programme for Children...
        </a>
      </div>
      <div class="data-cell">
        <div class="job-type">Permanent - Retained</div>
      </div>
      <div class="data-cell">
        <div class="job-location">
          <i class="material-icons">location_on</i>
          Leeds, ENG
        </div>
      </div>
      <div class="data-cell">
        <a class="go-to-job overlay" href="/job/<id>"></a>
      </div>
    </div>

Output is `outputs/green_park_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/green_park_scraper.py
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup, Tag
from scraper_utils import abs_url, clean_text
from website_scanner import USER_AGENT

# Green Park's old Loxo board (loxo.co/green-park) went 404 some time
# after 1 June 2026. Since then their "Jobs" link points at a Microsoft
# Power Pages portal. Its listing table is filled by a JSON POST to
# `/_services/entity-grid-data.json/<grid id>` which needs:
#   - the base64 view config from the page's `data-view-layouts`
#   - an anti-forgery token from `/_layout/tokenhtml` (plus its cookie)
# Worked out 3 Nov 2026 from the browser's own request. The Loxo HTML
# parser below is kept for the old fixture tests only.
LOXO_BASE = "https://loxo.co"
PORTAL_BASE = "https://greenpark.powerappsportals.com"
LISTINGS_URL = f"{PORTAL_BASE}/Job-Listing/"

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/green_park_trustee_roles.csv"
)

_RESPONSE_DUMP_PATH = Path(__file__).resolve().parent.parent.parent.parent / (
    "outputs/green_park_response_dump.html"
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

# Strict trustee-shape filter — Green Park's listings include many
# paid CEO / Director / Head of X roles. Drop those.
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
    location: Optional[str] = None
    job_type: Optional[str] = None
    charity_name: Optional[str] = None
    sector: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _icon_stripped_text(tag: Optional[Tag]) -> Optional[str]:
    """Many Loxo fields embed a `<i class="material-icons">` icon
    inline with the value text. Strip the icon first.
    """
    if tag is None:
        return None
    for icon in list(tag.find_all("i")):
        icon.extract()
    text = clean_text(tag.get_text(" ", strip=True))
    return text or None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="jobs-listing-card">` into a Role.

    Returns None if the card has neither a title nor a link.
    """
    role = Role()

    title_link = card.find("a", class_="job-title")
    if title_link:
        role.role_title = clean_text(title_link.get_text(" ", strip=True)) or None
        href = title_link.get("href", "").strip()
        if href:
            role.role_url = abs_url(href, LOXO_BASE)

    role.job_type = _icon_stripped_text(card.find(class_="job-type"))
    role.location = _icon_stripped_text(card.find(class_="job-location"))

    if not role.role_title and not role.role_url:
        return None
    return role


def parse_html(html: str) -> list[Role]:
    """Parse all `.jobs-listing-card` from the Loxo listings page."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all("div", class_="jobs-listing-card")
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def _attr(record: dict, suffix: str):
    """Return (value, formatted) for the attribute whose name ends
    with `suffix` (lookup columns carry an alias prefix)."""
    for a in record.get("Attributes", []):
        name = a.get("Name", "")
        if name == suffix or name.endswith("." + suffix):
            return a.get("Value"), a.get("FormattedValue")
    return None, None


def _text(value, formatted) -> Optional[str]:
    if isinstance(value, dict):
        value = value.get("Name")
    text = formatted or (value if isinstance(value, str) else None)
    return clean_text(text) or None if text else None


def parse_portal_records(payload: dict) -> list[Role]:
    """Turn the entity-grid JSON into Roles."""
    roles: list[Role] = []
    for rec in payload.get("Records", []):
        title = _text(*_attr(rec, "colleagu_name"))
        status = _text(*_attr(rec, "statuscode"))
        if status and status.lower() not in ("live", "active"):
            continue
        rec_id = rec.get("Id") or _attr(rec, "colleagu_jobadvertid")[0]
        role = Role(
            role_title=title,
            role_url=f"{PORTAL_BASE}/Job-Details/?id={rec_id}" if rec_id else None,
            location=_text(*_attr(rec, "colleagu_workingataddresscity")),
            charity_name=_text(*_attr(rec, "colleagu_hiringcompany")),
            sector=_text(*_attr(rec, "colleagu_industrylookup")),
        )
        if role.role_title or role.role_url:
            roles.append(role)
    return roles


def fetch_portal_roles() -> tuple[Optional[list[Role]], Optional[str]]:
    """Fetch every page of the portal grid. Returns (roles, error)."""
    import httpx

    headers = {"User-Agent": USER_AGENT}
    try:
        with httpx.Client(headers=headers, timeout=30.0, follow_redirects=True) as client:
            page = client.get(LISTINGS_URL)
            if page.status_code != 200:
                return None, f"listing page HTTP {page.status_code}"
            _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
            _RESPONSE_DUMP_PATH.write_text(page.text, encoding="utf-8")
            grid = BeautifulSoup(page.text, "html.parser").find(
                attrs={"data-view-layouts": True}
            )
            if grid is None or not grid.get("data-get-url"):
                return None, "no entity grid on listing page (layout changed?)"
            layouts = json.loads(base64.b64decode(grid["data-view-layouts"]))
            layout = layouts[0]
            token_html = client.get(f"{PORTAL_BASE}/_layout/tokenhtml").text
            m = re.search(r'value="([^"]+)"', token_html)
            if not m:
                return None, "no anti-forgery token"
            roles: list[Role] = []
            page_no, paging_cookie = 1, ""
            while page_no <= 20:
                body = {
                    "base64SecureConfiguration": layout["Base64SecureConfiguration"],
                    "sortExpression": layout.get("SortExpression") or "",
                    "search": None,
                    "page": page_no,
                    "pageSize": layout.get("PageSize") or 50,
                    "pagingCookie": paging_cookie,
                    "filter": None,
                    "metaFilter": None,
                    "nlSearchFilter": None,
                    "timezoneOffset": 0,
                    "customParameters": [],
                }
                resp = client.post(
                    f"{PORTAL_BASE}{grid['data-get-url']}",
                    json=body,
                    headers={
                        "__RequestVerificationToken": m.group(1),
                        "X-Requested-With": "XMLHttpRequest",
                        "Referer": LISTINGS_URL,
                    },
                )
                if resp.status_code != 200:
                    return None, f"grid data HTTP {resp.status_code}"
                payload = resp.json()
                roles.extend(parse_portal_records(payload))
                if not payload.get("MoreRecords"):
                    break
                paging_cookie = payload.get("NextPagePagingCookie") or ""
                page_no += 1
            return roles, None
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to outputs/green_park_trustee_roles.csv."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for r in roles:
            writer.writerow({
                "role_title": r.role_title,
                # Green Park's title prefix often encodes the charity
                # name (e.g. "BookTrust - Head of Programme..."). We
                # leave charity_name None; the semantic ranker reads
                # the prefix from the title.
                "charity_name": r.charity_name,
                "location": r.location,
                "time_commitment": r.job_type,
                "closing_date": None,
                "description": None,
                "role_url": r.role_url,
                "charity_url": None,
                "source": "green_park",
                "scraped_at": timestamp,
                "salary": None,
                "sector": r.sector,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed OR live fetch returned >=0 trustee cards
        2 — live fetch failed
        3 — live fetch returned 200 but parsed 0 cards at all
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
        kept = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
        dropped = len(all_roles) - len(kept)
        print(f"Parsed {len(all_roles)} cards from fixture; "
              f"{len(kept)} trustee-shape, {dropped} dropped (paid).")
        write_csv(kept)
        return 0

    print(f"  fetching {LISTINGS_URL}")
    all_roles, error = fetch_portal_roles()
    if error or all_roles is None:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place - non-zero exit)")
        return 2

    kept = [r for r in all_roles if _is_trustee_shaped(r.role_title)]
    dropped = len(all_roles) - len(kept)
    print(f"\nLive fetch: {len(all_roles)} listings; "
          f"{len(kept)} trustee-shape, {dropped} dropped (paid).")

    if len(all_roles) == 0:
        print("    No listings returned - keeping previous CSV in place.")
        return 3

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
