"""
One-off discovery script: fetch one NCVO Jobs trustee-listings page
and dump enough information about its HTML structure that we can
write a proper scraper without guessing.

NCVO Jobs is powered by CharityJob, so the markup may resemble
CharityJob's standard listing format. But it's hosted on a separate
subdomain (jobs.ncvo.org.uk) and the templates may differ — hence
this discovery pass.

Output tells us:
- whether the fetch even works
- how many role-card links we find
- the HTML structure surrounding each card
- pagination shape

Run:
    python src\\explore_ncvo.py
"""

import sys
from collections import Counter

from bs4 import BeautifulSoup
from website_scanner import _http_get

# Trustee-keyword listings URL (no other filters).
NCVO_LISTINGS_URL = "https://jobs.ncvo.org.uk/?keywords=trustee&sort=keyword"


# Common path patterns CharityJob-style sites use for individual job pages.
# We'll try each and see which one returns hits on this page.
CANDIDATE_PATH_PREFIXES = (
    "/jobs/",
    "/job/",
    "/vacancy/",
    "/vacancies/",
    "/role/",
    "/roles/",
    "/listings/",
    "/listing/",
    "/posting/",
    "/postings/",
    "/opportunity/",
    "/opportunities/",
)


def main() -> None:
    print(f"Fetching: {NCVO_LISTINGS_URL}")
    final_url, status, html, error = _http_get(NCVO_LISTINGS_URL)

    if error:
        print(f"  ERROR: {error}")
        sys.exit(1)

    print(f"  Status: {status}")
    print(f"  Final URL: {final_url}")
    print(f"  HTML size: {len(html):,} chars")
    print()

    soup = BeautifulSoup(html, "html.parser")

    # NCVO/CharityJob's filter sidebar uses URLs like
    # `/jobs/<filter-name>?keywords=trustee&...` which would otherwise
    # masquerade as role-page links. Real job-detail links don't carry
    # the search-pass-through query params, so we use that to distinguish.
    def is_filter_link(href: str) -> bool:
        return "?keywords=" in href or "&keywords=" in href

    # 1) Find which path prefix is used for individual role pages.
    # Case-insensitive — NCVO/CharityJob actually uses /Jobs/ with a
    # capital J, which my lowercase candidate list missed first time.
    print("=== Path-prefix scan (excluding filter pass-through links) ===")
    prefix_counts: Counter = Counter()
    for a in soup.find_all("a", href=True):
        if is_filter_link(a["href"]):
            continue
        href_lower = a["href"].lower()
        for prefix in CANDIDATE_PATH_PREFIXES:
            if prefix in href_lower:
                prefix_counts[prefix] += 1
                break
    if prefix_counts:
        for prefix, n in prefix_counts.most_common():
            print(f"  {prefix:<20} {n} links")
    else:
        print("  no matching prefixes found")

    # 2) Most-likely role link path. Take the most common prefix.
    role_prefix = prefix_counts.most_common(1)[0][0] if prefix_counts else None
    print()

    if not role_prefix:
        # No common prefix — show first 40 NON-filter links so we can
        # spot the real pattern by eye.
        print("=== Fallback: first 40 non-filter links on page ===")
        shown = 0
        for a in soup.find_all("a", href=True):
            if is_filter_link(a["href"]):
                continue
            href = a["href"][:80]
            text = a.get_text(strip=True)[:60]
            print(f"  href={href:<80}  text={text}")
            shown += 1
            if shown >= 40:
                break
        return

    # 3) Identify role cards using that prefix, dedupe by href.
    # Case-insensitive prefix check (NCVO uses /Jobs/, capital J).
    # Also exclude filter pass-through links (they all carry ?keywords=).
    seen = set()
    role_links = []
    for a in soup.find_all("a", href=True):
        if role_prefix not in a["href"].lower():
            continue
        if is_filter_link(a["href"]):
            continue
        if a["href"] in seen:
            continue
        seen.add(a["href"])
        role_links.append(a)

    print(f"=== Unique role links: {len(role_links)} ===")
    for a in role_links[:5]:
        print(f"  {a['href']}  -  {a.get_text(strip=True)[:60]}")
    print()

    if not role_links:
        return

    # 4) Walk up the DOM around the first 3 to figure out the card boundary.
    print("=== HTML structure around first 3 role links ===")
    for i, link in enumerate(role_links[:3], start=1):
        print(f"\n--- Role {i} ---")
        print(f"  href: {link['href']}")
        print(f"  text: {link.get_text(strip=True)[:100]}")
        parent = link.parent
        for depth in range(7):
            if parent is None or parent.name == "body":
                break
            parent_class = parent.get("class") or []
            print(f"  parent[{depth}]: <{parent.name} class={parent_class}>")
            parent = parent.parent

    # 5) Save first card to a file for easy inspection.
    if role_links:
        first = role_links[0]
        card = first
        for _ in range(8):
            if card.parent is None:
                break
            card = card.parent
            text_content = card.get_text(separator=" ", strip=True)
            # A real card should mention the role title, charity name,
            # and ideally a closing date/location too. Stop when we have
            # a chunk of meaningful text.
            if len(text_content) > 200:
                break

        from pathlib import Path
        out_path = Path("outputs/ncvo_card_sample.html")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(str(card), encoding="utf-8")

        print()
        print(f"=== Card HTML written to {out_path} ({len(str(card)):,} chars) ===")
        print()
        print("=== First 4000 chars of card HTML (terminal preview) ===")
        print(str(card)[:4000])

    # 6) Pagination check.
    print()
    print("=== Pagination ===")
    next_links = [
        a for a in soup.find_all("a", href=True)
        if any(p in a["href"] for p in ("?page=", "&page=", "?p=", "&p="))
    ]
    print(f"  links with page param: {len(next_links)}")
    for a in next_links[:5]:
        print(f"    {a['href']}")


if __name__ == "__main__":
    main()
