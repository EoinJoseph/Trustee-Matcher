"""
One-off discovery script: fetch one Reach trustee-role listings page
and dump enough information about its HTML structure that we can
write a proper scraper without guessing.

This is exploratory and may be deleted once src/reach_scraper.py is
written. Output tells us:

- whether the fetch even works (some sites block scripted clients)
- how many role-card links we find
- the HTML structure surrounding a role card so we know which CSS
  selector / class names to target

Run:
    python src\\explore_reach.py
"""

import sys

from bs4 import BeautifulSoup
from website_scanner import _http_get

# Reach's "Search opportunities" page filtered to TRUSTEE roles only.
#
# field_term_opportunity_type[435]=435 — type ID 435 maps to "Trustee"
# on Reach. (Discovered by applying the Trustee filter in their UI and
# observing the resulting URL params.)
#
# Stripped of the empty geolocation params for clarity. The same URL
# without params returns all 1622 opportunities of any type.
REACH_TRUSTEE_LISTINGS_URL = (
    "https://reachvolunteering.org.uk/search/opportunities"
    "?field_term_opportunity_type%5B435%5D=435"
    "&sort_by=search_api_relevance_1"
)


def main() -> None:
    print(f"Fetching: {REACH_TRUSTEE_LISTINGS_URL}")
    final_url, status, html, error = _http_get(REACH_TRUSTEE_LISTINGS_URL)

    if error:
        print(f"  ERROR: {error}")
        sys.exit(1)

    print(f"  Status: {status}")
    print(f"  Final URL: {final_url}")
    print(f"  HTML size: {len(html):,} chars")
    print()

    soup = BeautifulSoup(html, "html.parser")

    # 1) Identify which links on this page point at individual role pages.
    # Reach role URLs follow the pattern /opp/<slug>. Each role card
    # also contains a /org/<slug> link to the charity, but we want the
    # role itself.
    role_links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("/opp/") or "/opp/" in href:
            role_links.append(a)

    # Dedupe by href — each card on Reach has both a title link and a
    # "View role" link pointing at the same opportunity URL.
    seen_hrefs = set()
    deduped_role_links = []
    for a in role_links:
        if a["href"] in seen_hrefs:
            continue
        seen_hrefs.add(a["href"])
        deduped_role_links.append(a)

    print(f"=== Role-link candidates: {len(role_links)} (deduped: {len(deduped_role_links)}) ===")
    role_links = deduped_role_links

    if not role_links:
        # Fallback: show all links to help us figure out the right pattern.
        print()
        print("No /opp/ links found. Showing first 30 links on the page:")
        all_links = soup.find_all("a", href=True)
        for a in all_links[:30]:
            print(f"  href={a['href'][:80]:<80}  text={a.get_text(strip=True)[:60]}")
        return

    # 2) For the first 3 role links, walk up the DOM showing each parent's
    # tag and class. That tells us which container is the "card" so we can
    # target it cleanly in the scraper.
    print()
    print("=== HTML structure around first 3 role links ===")
    for i, link in enumerate(role_links[:3], start=1):
        print(f"\n--- Role {i} ---")
        print(f"  href: {link['href']}")
        print(f"  text: {link.get_text(strip=True)[:100]}")
        parent = link.parent
        for depth in range(6):
            if parent is None or parent.name == "body":
                break
            parent_class = parent.get("class") or []
            parent_id = parent.get("id") or ""
            id_str = f" id={parent_id!r}" if parent_id else ""
            print(f"  parent[{depth}]: <{parent.name} class={parent_class}{id_str}>")
            parent = parent.parent

    # 3) Show the FULL HTML of the first role card so we can see all the
    # surrounding metadata (charity name, location, date, etc.).
    # Walk up until we find a parent containing both the role link and a
    # /org/ link (the charity), which should be the full card.
    if role_links:
        print()
        print("=== Full HTML of the card containing role 1 ===")
        card = role_links[0]
        for _ in range(8):
            if card.parent is None:
                break
            card = card.parent
            # Stop once this parent contains both a /opp/ and a /org/ link
            # — that's almost certainly the full card.
            has_opp = card.find("a", href=lambda h: h and "/opp/" in h) is not None
            has_org = card.find("a", href=lambda h: h and h.startswith("/org/")) is not None
            if has_opp and has_org:
                break
        # Save full HTML to disk so we can inspect at leisure regardless
        # of terminal scrollback.
        out_path = "outputs/reach_card_sample.html"
        from pathlib import Path as _Path
        _Path("outputs").mkdir(exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(str(card))
        print(f"  Full HTML written to {out_path} ({len(str(card)):,} chars).")
        print()
        print("=== First 5000 chars of card HTML (terminal preview) ===")
        print(str(card)[:5000])

    # 4) Pagination check — does the page expose total count or a "next" link?
    print()
    print("=== Pagination / counts ===")
    pagination = soup.find_all(["nav", "ul", "li"], class_=lambda c: c and "pager" in " ".join(c).lower())
    print(f"  pager-like elements: {len(pagination)}")
    next_links = [a for a in soup.find_all("a", href=True) if "page=" in a["href"]]
    print(f"  links with ?page= param: {len(next_links)}")
    if next_links[:3]:
        for a in next_links[:3]:
            print(f"    {a['href']}")


if __name__ == "__main__":
    main()
