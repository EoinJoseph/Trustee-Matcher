"""
One-off discovery: fetch Third Sector's "Trustees and Chair" category
page and find the markup pattern for role cards.

URL: https://jp.thirdsector.co.uk/jobs/trustees-and-chair

Third Sector has a dedicated category URL for trustee/chair roles —
cleaner than NCVO (no keyword juggling needed). Probably similar
structure to a Drupal/Bootstrap job board: outer card with title link,
charity name, location, salary, dates.

Same playbook as the Reach/NCVO explorers: fetch the page, find the
role-link path pattern, walk the DOM to identify the card boundary,
save the first card to disk for inspection, report pagination shape.

Run:
    python src\\explore_thirdsector.py
"""

import sys
from collections import Counter
from pathlib import Path

from bs4 import BeautifulSoup
from website_scanner import _http_get

LISTINGS_URL = "https://jp.thirdsector.co.uk/jobs/trustees-and-chair"


# Common path patterns charity job boards use for individual role pages.
# Third Sector uses /jobdetail/<id>/<slug> — confirmed by inspecting
# a "View Details" link in the browser.
CANDIDATE_PATH_PREFIXES = (
    "/jobdetail/",      # ← Third Sector
    "/job/",
    "/jobs/",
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
    print(f"Fetching: {LISTINGS_URL}")
    final_url, status, html, error = _http_get(LISTINGS_URL)

    if error:
        print(f"  ERROR: {error}")
        sys.exit(1)

    print(f"  Status: {status}")
    print(f"  Final URL: {final_url}")
    print(f"  HTML size: {len(html):,} chars")
    print()

    soup = BeautifulSoup(html, "html.parser")

    # 1) Path-prefix scan, case-insensitive, excluding the category page
    # itself ("/jobs/trustees-and-chair") which would otherwise match
    # the "/jobs/" prefix and dominate the count.
    print("=== Path-prefix scan ===")
    prefix_counts: Counter = Counter()
    examples: dict = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        href_lower = href.lower()
        # Skip the category page itself
        if href.endswith("/jobs/trustees-and-chair") or href.endswith("/jobs/trustees-and-chair/"):
            continue
        # Skip filter/category-style links (e.g. /jobs/<category-slug>)
        # by requiring something that looks like an ID — digits, or a
        # long slug. We'll see what wins.
        for prefix in CANDIDATE_PATH_PREFIXES:
            if prefix in href_lower:
                prefix_counts[prefix] += 1
                if prefix not in examples:
                    examples[prefix] = href
                break

    for prefix, n in prefix_counts.most_common():
        print(f"  {prefix:<20} {n:>3} links     example: {examples[prefix]}")

    if not prefix_counts:
        print("  no matching prefixes found")
        print()
        print("=== Fallback: first 30 links ===")
        for a in soup.find_all("a", href=True)[:30]:
            href = a["href"][:80]
            text = a.get_text(strip=True)[:60]
            print(f"  href={href:<80}  text={text}")
        return

    role_prefix = prefix_counts.most_common(1)[0][0]

    # 2) Find unique role links (deduped by href).
    seen = set()
    role_links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if role_prefix not in href.lower():
            continue
        if href.endswith("/jobs/trustees-and-chair") or href.endswith("/jobs/trustees-and-chair/"):
            continue
        if href in seen:
            continue
        seen.add(href)
        role_links.append(a)

    print()
    print(f"=== Unique role-link candidates: {len(role_links)} ===")
    for a in role_links[:5]:
        print(f"  {a['href'][:80]:<80}  text: {a.get_text(strip=True)[:50]}")

    if not role_links:
        return

    # 3) Walk up the DOM around the first 3 to identify the card boundary.
    print()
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

    # 4) Save first card to disk for full inspection.
    if role_links:
        first = role_links[0]
        card = first
        for _ in range(8):
            if card.parent is None:
                break
            card = card.parent
            text_content = card.get_text(separator=" ", strip=True)
            if len(text_content) > 200:
                break

        out_path = Path("outputs/thirdsector_card_sample.html")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(str(card), encoding="utf-8")

        print()
        print(f"=== Card HTML saved to {out_path} ({len(str(card)):,} chars) ===")
        print()
        print("=== First 4000 chars of card HTML (terminal preview) ===")
        print(str(card)[:4000])

    # 5) Pagination check.
    print()
    print("=== Pagination ===")
    next_links = [
        a for a in soup.find_all("a", href=True)
        if any(p in a["href"].lower() for p in ("?page=", "&page=", "/page/", "?p="))
    ]
    print(f"  links with page param: {len(next_links)}")
    for a in next_links[:5]:
        print(f"    {a['href']}")


if __name__ == "__main__":
    main()
