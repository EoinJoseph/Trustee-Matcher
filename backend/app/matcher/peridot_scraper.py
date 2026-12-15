"""
Scrape trustee / chair / NED / board roles from Peridot Partners' jobs
board (https://www.peridotpartners.co.uk/).

Why this scraper exists:
    Peridot Partners is a UK exec-search and recruitment firm with a
    visible board / governor / trustee practice. They publish all
    current trustee-style positions on their public jobs board and
    expose a dedicated taxonomy URL that pre-filters to the relevant
    role types — exactly the categorisation we'd otherwise have to
    do ourselves with a regex.

Why we trust Peridot's filter URL (and DON'T regex-filter on top):
    Peridot's "Trustees | Non-Exec Directors | Board Members" filter
    is curated by their own classification step, and it catches roles
    our trustee-shape regex would miss:

      - "Specialist Advisers: Audit Committee" — a genuine board-level
        advisory role; our regex matches "committee member" but not
        bare "Audit Committee".
      - "Treasurer | Society of St James" — a board treasurer is a
        trustee role in UK charity governance, but the title contains
        no chair/trustee/NED/governor word the regex looks for.

    Both of those are real Peridot listings in the saved fixture.
    Their URL filter knows; our regex doesn't. Trusting the URL gives
    us broader coverage with no extra cost.

    We DO still log a warning when a role from the trusted URL
    doesn't pass `_is_trustee_shaped`, so a future Peridot taxonomy
    drift (e.g. them re-categorising paid CEO roles into the trustee
    bucket) is visible in the logs.

Page structure (saved fixture in
    `outputs/exec_search_html_samples/peridot_trustee_roles.html`):

The /job-role/board-governors-trustees-members/ page server-renders
all currently-open opportunities under that taxonomy as a single
<section class="job-list container"> block. Each card is a
`<div class="col-sm-6 element-margin-bottom-all">` direct child of
that section's first `<div class="row">`:

    <section class="job-list container">
      <div class="row">
        <div class="col-sm-6 element-margin-bottom-all">
          <div class="underline-block-wrapper">
            <div class="row">
              <div class="col-lg-4">
                <a href="..."><img .../></a>
              </div>
              <div class="col-lg-8">
                <h2>
                  <a href="https://www.peridotpartners.co.uk/jobs/<slug>/">
                    Role Title | Charity Name
                  </a>
                </h2>
                <ul>
                  <li><strong>Role:</strong> Chairs | Board and Committee</li>
                  <li><strong>Location:</strong> Portsmouth</li>
                  <li><strong>Salary:</strong> Reasonable expenses paid</li>
                  <li><strong>Closing date:</strong> 9 a.m. Wednesday 3rd June</li>
                </ul>
              </div>
            </div>
          </div>
        </div>
        ... more col-sm-6 cards ...
      </div>
    </section>

Title splitting:
    Titles are formatted "Role Title | Charity Name" with a single
    pipe separator (with surrounding spaces). We split on " | " —
    the first part is the role title, the second is the charity.
    A few fixture examples:

      "Deputy Chair and Trustee (two roles) | University of
       Portsmouth Students' Union"
        → title: "Deputy Chair and Trustee (two roles)"
        → charity: "University of Portsmouth Students' Union"

      "Chair | Photofusion"
        → title: "Chair"
        → charity: "Photofusion"

Output is `outputs/peridot_trustee_roles.csv`, picked up
automatically by `match_advertised.py`'s
`INPUT_GLOB = "*_trustee_roles.csv"`.

Run:
    python backend/app/matcher/peridot_scraper.py

Fixture-based parsing (no live fetch):
    python backend/app/matcher/peridot_scraper.py --fixture outputs/exec_search_html_samples/peridot_trustee_roles.html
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

PERIDOT_BASE = "https://www.peridotpartners.co.uk"
# Pre-filtered taxonomy URL — Peridot's own "Trustees | Non-Exec
# Directors | Board Members" filter. Using this URL means we don't
# have to second-guess Peridot's own categorisation; see the
# top-of-file docstring for why we trust it.
LISTINGS_URL = f"{PERIDOT_BASE}/job-role/board-governors-trustees-members/"

# Peridot's WAF rejects bot-shaped clients with a 403. We've
# observed empirically that:
#
#   - Default UA (`TrusteesUnlimitedMatcher/0.1`)         → 403
#   - Browser UA alone                                    → 403
#   - Browser UA + full Chrome-style header set           → 200 OK
#
# So we send the full Chrome header bundle. No Playwright / TLS
# impersonation needed; httpx with the right headers is sufficient.
# (If this ever stops working, the next escalation in the
# `website_scanner._http_get_with_fallback` handbook is curl_cffi —
# but we removed that dependency after Saxbam, so adding it back
# would be a deliberate decision.)
#
# IMPORTANT — Accept-Encoding gotcha (8 May 2026):
#     A real Chrome request advertises `gzip, deflate, br, zstd`.
#     We deliberately advertise ONLY `gzip, deflate` here, because
#     `httpx` only decodes brotli when the optional `brotli`
#     package is installed (it isn't, by design — fewer deps), and
#     `zstd` requires `zstandard`. If we advertise br/zstd that we
#     can't decode, Peridot takes us at our word and sends a
#     compressed body we can't read — the symptom is a 200 OK
#     response of binary garbage that BeautifulSoup parses to
#     zero cards. That was exactly what happened on the first
#     real-network run; full write-up in
#     `docs/considerations.md`.
_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)
_BROWSER_HEADERS = {
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8,"
        "application/signed-exchange;v=b3;q=0.7"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
    # See top-of-block note. Only advertise encodings httpx can
    # decode without optional dependencies.
    "Accept-Encoding": "gzip, deflate",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Ch-Ua": '"Google Chrome";v="130", "Chromium";v="130", "Not?A_Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
}

OUTPUT_PATH = Path("outputs/peridot_trustee_roles.csv")

# On every live fetch we dump the raw response body to this path
# BEFORE parsing. This started as a one-off diagnostic for the
# 5 May 2026 "200 OK but 0 cards" case (where Peridot was suspected
# of serving a stripped page to bot-shaped clients), and we kept
# it because it's a tiny file in a gitignored directory and it
# pays for itself the first time anything goes wrong with this
# scraper. If the dump file is identical to the saved-from-browser
# fixture, the parser is the problem; if it differs, Peridot is
# the problem. That single comparison is far quicker than
# re-instrumenting every time the scraper misbehaves.
_RESPONSE_DUMP_PATH = Path("outputs/peridot_response_dump.html")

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


# Trustee-shape regex used by Peridot ONLY as a soft signal: when
# a role from the trusted URL doesn't match, we log a warning but
# keep the role. That way a future taxonomy drift on Peridot's
# side is visible in the logs but doesn't silently drop genuine
# board roles.
#
# Plural-friendly: every compound term accepts singular OR plural
# (`council\s+members?` matches both "Council Member" and "Council
# Members"). Necessary because Peridot lists multi-seat
# vacancies in the plural ("Lay Council Members", "Board
# Directors") which would otherwise spam false-positive
# warnings. The Odgers / Saxbam copies of this regex are
# separate and stricter — those scrapers use the regex as a
# hard gate, so expanding it there is a behavioural change to
# defer until we have a reason.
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
    r"treasurer|"  # Peridot-specific: charity treasurers ARE trustee
                   # roles by UK charity-governance convention. Other
                   # firms tend to title these "Trustee Treasurer" or
                   # "Honorary Treasurer", which we already match on
                   # "trustee"; Peridot writes them bare as "Treasurer".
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
    charity_url: Optional[str] = None
    location: Optional[str] = None
    time_commitment: Optional[str] = None
    closing_date: Optional[str] = None
    salary: Optional[str] = None
    description: Optional[str] = None
    sector: Optional[str] = None


def _is_trustee_shaped(title: Optional[str]) -> bool:
    """True if the role title matches the trustee-shape regex.

    Used here only for the warn-on-miss path — peridot doesn't
    REJECT non-matching titles because Peridot's filter URL is
    already curated. See top-of-file docstring.
    """
    if not title:
        return False
    return bool(_TRUSTEE_SHAPED_TITLE_RE.search(title))


def _split_title_and_charity(combined: str) -> tuple[str, Optional[str]]:
    """Split a "Role Title | Charity Name" string on the pipe.

    Peridot consistently uses " | " (space-pipe-space) as the
    separator, but we accept a bare "|" too for robustness against
    occasional formatting drift. If no pipe is present the whole
    string is returned as the title with charity=None.
    """
    if "|" not in combined:
        return combined.strip(), None
    head, _, tail = combined.partition("|")
    title = head.strip()
    charity = tail.strip() or None
    return title, charity


def _extract_li_field(card: Tag, label: str) -> Optional[str]:
    """Pull the value out of a `<li><strong>Label:</strong> value</li>`.

    Peridot lays each card's metadata out as a flat <ul> with one
    <li> per field, prefixed with a <strong> containing the label
    + colon. Returns None if no <li> with that label is found.
    """
    label_lc = label.lower().rstrip(":") + ":"
    for li in card.find_all("li"):
        text = li.get_text(" ", strip=True)
        if text.lower().startswith(label_lc):
            value = text[len(label_lc):].strip()
            return clean_text(value)
    return None


def parse_card(card: Tag) -> Optional[Role]:
    """Parse one `<div class="col-sm-6 ...">` block into a Role.

    Returns None for cards missing both a title and a link — those
    are safer to drop than to emit half-formed.
    """
    role = Role()

    h2 = card.find("h2")
    title_link = h2.find("a") if h2 else None
    if title_link:
        combined = clean_text(title_link.get_text(" ", strip=True))
        if combined:
            title, charity = _split_title_and_charity(combined)
            role.role_title = title or None
            role.charity_name = charity
        href = title_link.get("href")
        role.role_url = abs_url(href, PERIDOT_BASE)

    role.location = _extract_li_field(card, "Location")
    role.salary = _extract_li_field(card, "Salary")
    role.closing_date = _extract_li_field(card, "Closing date")
    # Peridot's "Role:" field is their own taxonomy classification
    # (e.g. "Chairs | Board and Committee", "Education | Board &
    # Governor Roles"). We surface it as `sector` for downstream
    # scoring/display — same field shape as the other scrapers.
    role.sector = _extract_li_field(card, "Role")

    if not role.role_title and not role.role_url:
        return None
    return role


def _extract_pagination_urls(html: str) -> list[str]:
    """Return URLs for pages 2..N as found in the response's
    pagination markup. Returns [] when the page has no
    pagination (i.e. one page is the whole listing).

    WordPress renders pagination as `<a class="page-numbers"
    href="...">N</a>` links. We extract the URLs verbatim
    rather than guessing the URL pattern (some installs use
    `/page/2/` pretty permalinks, others use `?paged=2` query
    strings — taking what WordPress emits sidesteps the choice).

    Page 1 is excluded from the returned list because we always
    have it already (it's the URL we just fetched). Duplicate
    URLs are dropped (some themes emit the same Page 2 link
    in multiple places).
    """
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    seen: set[str] = set()
    for a in soup.find_all("a", class_="page-numbers"):
        href = a.get("href")
        text = a.get_text(strip=True)
        if not href or not text.isdigit():
            # Skip "Next →" / "Previous" / "..." links — only
            # numbered page links carry the absolute URL we want.
            continue
        if int(text) <= 1:
            continue
        url = abs_url(href, PERIDOT_BASE) or href
        if url in seen:
            continue
        seen.add(url)
        urls.append(url)

    # Sort by page number so we fetch in order. Both URL flavours
    # (/page/N/ and ?paged=N) carry the number where regex below
    # finds it.
    def _page_num(u: str) -> int:
        m = re.search(r"/page/(\d+)/", u) or re.search(r"paged=(\d+)", u)
        return int(m.group(1)) if m else 0
    urls.sort(key=_page_num)
    return urls


def parse_html(html: str) -> list[Role]:
    """Parse all listing cards from a saved or freshly-fetched HTML
    string. Exposed separately from the live-fetch flow so tests can
    drive parsing off a stable fixture.
    """
    soup = BeautifulSoup(html, "html.parser")
    job_list = soup.find(class_="job-list")
    if job_list is None:
        return []
    row = job_list.find("div", class_="row")
    if row is None:
        return []
    # Each card is a direct child of the listing row. recursive=False
    # is important — each card has its own inner `<div class="row">`
    # with its own col-* children, and we don't want to walk into them.
    cards = row.find_all(
        "div",
        class_="col-sm-6",
        recursive=False,
    )
    parsed = [parse_card(c) for c in cards]
    return [r for r in parsed if r is not None]


def write_csv(roles: list[Role]) -> None:
    """Write the kept roles to `outputs/peridot_trustee_roles.csv`."""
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
                "source": "peridot",
                "scraped_at": timestamp,
                "salary": r.salary,
                "sector": r.sector,
            })
    print(f"\nWrote {len(roles)} role(s) to {OUTPUT_PATH}.")


def main() -> int:
    """Entry point. Returns a process exit code:
        0 — fixture parsed (any count) OR live fetch returned >=1 card
        2 — live fetch failed (proxy block, 403/timeout, etc.)
        3 — live fetch returned 200 but parsed 0 cards
            (almost certainly bot detection / WAF interference;
            the dumped response at outputs/peridot_response_dump.html
            tells us what Peridot actually sent)

    Returning non-zero on live failure matters because
    `refresh_advertised_sources.py` treats non-zero as "scraper
    failed, keep its previous CSV." Without that, a single bad
    fetch would silently overwrite the CSV with header-only and
    every researcher would see Peridot suddenly contributing zero
    matches.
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
        warned = sum(1 for r in kept if not _is_trustee_shaped(r.role_title))
        print(f"Parsed {len(kept)} cards from fixture; "
              f"{warned} title(s) not matching trustee-shape regex "
              f"(kept on Peridot's authority).")
        write_csv(kept)
        return 0

    # Live mode: distinguish three outcomes —
    #   1. Fetch FAILED                  → exit 2, keep previous CSV
    #   2. Fetch OK but parsed 0 cards   → exit 3, keep previous CSV
    #   3. Fetch OK with N>=1 cards      → exit 0, overwrite CSV
    #
    # The 0-card-from-live case almost certainly means the response
    # is wrong-shaped (bot challenge page, stripped layout, etc.)
    # rather than "Peridot genuinely has no current trustee roles" —
    # the saved fixture has 8 cards and the URL is curated. So we
    # treat it as failure: keep the last good CSV, exit non-zero so
    # `refresh_advertised_sources.py` doesn't promote the empty
    # result.
    print(f"  fetching {LISTINGS_URL}")
    final_url, status, html, error = _http_get(
        LISTINGS_URL,
        user_agent=_BROWSER_USER_AGENT,
        extra_headers=_BROWSER_HEADERS,
    )
    if error or not html:
        print(f"    ERROR: {error}")
        print("    (keeping previous CSV in place — non-zero exit)")
        return 2

    # Dump the response BEFORE parsing — this is the bit that lets
    # us tell apart "Peridot served us a different page" from "our
    # parser broke" without having to re-run anything. We dump
    # page 1 only; if pagination ever breaks, the page-1 dump
    # plus the count of pages we discovered is enough to debug.
    _RESPONSE_DUMP_PATH.parent.mkdir(parents=True, exist_ok=True)
    _RESPONSE_DUMP_PATH.write_text(html, encoding="utf-8")
    has_job_list_marker = 'class="job-list' in html
    print(f"    HTTP {status}, {len(html):,} bytes, "
          f"final URL: {final_url}")
    print(f"    contains job-list class: {has_job_list_marker}")
    print(f"    raw response saved to {_RESPONSE_DUMP_PATH}")

    kept = parse_html(html)

    # Follow pagination. Peridot lists 8 roles per page across
    # ~4 pages under the trustee taxonomy. Without this loop,
    # we'd only ever return the first page.
    additional_page_urls = _extract_pagination_urls(html)
    if additional_page_urls:
        print(
            f"    pagination detected: {len(additional_page_urls)} "
            f"more page(s) to fetch"
        )
        for page_url in additional_page_urls:
            # Polite delay so Peridot doesn't flag a burst of
            # rapid-fire requests as a bot — even though we're
            # only 4 pages and would barely register, this is
            # the same courtesy other scrapers extend (Reach
            # paginates 80+ pages and uses a similar pace).
            time.sleep(0.5)
            print(f"  fetching {page_url}")
            _, p_status, p_html, p_error = _http_get(
                page_url,
                user_agent=_BROWSER_USER_AGENT,
                extra_headers=_BROWSER_HEADERS,
            )
            if p_error or not p_html:
                # Don't bail the whole scrape — keep what we've
                # got from page 1, log the failure. Better to
                # return 8 roles with a warning than 0 because
                # page 3 timed out.
                print(f"    WARN: page fetch failed: {p_error}")
                continue
            page_roles = parse_html(p_html)
            print(f"    HTTP {p_status}, parsed {len(page_roles)} card(s)")
            kept.extend(page_roles)

    if not kept:
        print()
        print("    Fetch returned 200 but parsed 0 cards.")
        print("    Compare the dump against the saved-from-browser "
              "fixture to see what Peridot actually served us:")
        print(f"      diff {_RESPONSE_DUMP_PATH} \\")
        print( "           outputs/exec_search_html_samples/peridot_trustee_roles.html")
        print("    (keeping previous CSV in place — non-zero exit)")
        return 3

    warned_non_trustee_shaped = 0
    for role in kept:
        if not _is_trustee_shaped(role.role_title):
            warned_non_trustee_shaped += 1
            print(
                f"    NOTE: kept on Peridot's authority, but title "
                f"doesn't match trustee-shape regex: "
                f"{role.role_title!r}"
            )

    print()
    print("Listings sweep:")
    print(f"  total roles on page (all kept):            {len(kept)}")
    print(f"  titles not matching trustee-shape regex:   {warned_non_trustee_shaped}")
    print( "  (kept anyway — Peridot's filter URL is the source of truth)")

    write_csv(kept)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
