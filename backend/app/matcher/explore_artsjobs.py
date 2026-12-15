"""
One-off discovery: fetch the ArtsJobs.org.uk trustee + voluntary
seniority listings page and find the role-card markup pattern.

URL (Trustee seniority + Voluntary seniority both selected, no
other filters):

    https://www.artsjobs.org.uk/jobs/search
        ?title=
        &seniority[]=88     ← Trustee
        &seniority[]=89     ← Voluntary
        &part_time=All

Combined fetch is intentional: many small charities advertise
trustee/board/chair roles in the *volunteer* section because
they're unpaid. The scraper later applies a "trustee-shaped"
secondary filter on the volunteer subset to keep board/chair/
governance/treasurer titles and reject "help at our jumble sale"
listings.

Run:
    python src\\explore_artsjobs.py
"""

import sys
from collections import Counter
from pathlib import Path

from bs4 import BeautifulSoup
from website_scanner import _http_get

LISTINGS_URL = (
    "https://www.artsjobs.org.uk/jobs/search"
    "?title="
    "&seniority%5B%5D=88"
    "&seniority%5B%5D=89"
    "&part_time=All"
)


# ArtsJobs uses /jobs/search/<numeric-id> for individual roles
# (confirmed via web-search earlier in the conversation). Add a few
# common alternatives just in case the listings link uses a different
# pattern than the search-result detail URL.
CANDIDATE_PATH_PREFIXES = (
    "/jobs/search/",
    "/jobs/",
    "/job/",
    "/vacancy/",
    "/vacancies/",
    "/role/",
    "/listing/",
    "/listings/",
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

    # Filter out the listings page itself + sidebar filter links — those
    # are the noisy ones that confused the Third Sector explorer first
    # time. Filter pass-through links carry our search params.
    def is_filter_passthrough(href: str) -> bool:
        return "seniority%5B%5D=" in href or "seniority[]=" in href

    # 1) Path-prefix scan to find the dominant role-page pattern.
    print("=== Path-prefix scan (excluding filter passthrough links) ===")
    prefix_counts: Counter = Counter()
    examples: dict = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if is_filter_passthrough(href):
            continue
        href_lower = href.lower()
        for prefix in CANDIDATE_PATH_PREFIXES:
            if prefix in href_lower:
                prefix_counts[prefix] += 1
                if prefix not in examples:
                    examples[prefix] = href
                break

    if not prefix_counts:
        print("  no matching prefixes found")
        print()
        print("=== Fallback: first 30 non-filter links ===")
        shown = 0
        for a in soup.find_all("a", href=True):
            if is_filter_passthrough(a["href"]):
                continue
            href = a["href"][:80]
            text = a.get_text(strip=True)[:60]
            print(f"  href={href:<80}  text={text}")
            shown += 1
            if shown >= 30:
                break
        return

    for prefix, n in prefix_counts.most_common():
        print(f"  {prefix:<22} {n:>3} links     example: {examples[prefix]}")

    role_prefix = prefix_counts.most_common(1)[0][0]
    print()

    # 2) Find unique role-link candidates (deduped).
    seen = set()
    role_links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if role_prefix not in href.lower():
            continue
        if is_filter_passthrough(href):
            continue
        if href in seen:
            continue
        seen.add(href)
        role_links.append(a)

    print(f"=== Unique role-link candidates: {len(role_links)} ===")
    for a in role_links[:5]:
        print(f"  {a['href'][:80]:<80}  text: {a.get_text(strip=True)[:50]}")
    print()

    if not role_links:
        return

    # 3) Walk up DOM around first 3 role links to find the card boundary.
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

    # 4) Save the first card to disk for full inspection.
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

        out_path = Path("outputs/artsjobs_card_sample.html")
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
