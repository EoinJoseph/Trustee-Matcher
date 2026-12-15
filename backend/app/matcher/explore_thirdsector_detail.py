"""
One-off discovery: fetch one Third Sector role detail page and find
where charity name and description live in the markup.

Listings give us role title, location, salary, time commitment, and a
"days left" countdown — but no charity name and no description. To
fix that we fetch each role's detail page (same pattern as NCVO),
which means we need to know the right selectors first.

Run:
    python src\\explore_thirdsector_detail.py
"""

import json
import sys
from pathlib import Path

from bs4 import BeautifulSoup
from website_scanner import _http_get

# Use the Trustees / Leprosy Mission role since we already know what to
# expect (the visible logo was The Leprosy Mission, the recruiter alt
# was Point 13 Media — so the detail page should show the charity name
# explicitly somewhere).
DETAIL_URL = "https://jp.thirdsector.co.uk/jobdetail/26628/trustees"


def main() -> None:
    print(f"Fetching: {DETAIL_URL}")
    final_url, status, html, error = _http_get(DETAIL_URL)
    if error:
        print(f"  ERROR: {error}")
        sys.exit(1)

    print(f"  Status: {status}")
    print(f"  Final URL: {final_url}")
    print(f"  HTML size: {len(html):,} chars")
    print()

    soup = BeautifulSoup(html, "html.parser")

    # 1) JSON-LD structured data — Google's job-posting schema. If
    # present, this is the gold standard.
    print("=== Strategy 1: JSON-LD structured data ===")
    jsonld_scripts = soup.find_all("script", type="application/ld+json")
    if jsonld_scripts:
        for i, script in enumerate(jsonld_scripts, start=1):
            print(f"\n  Block {i}:")
            try:
                data = json.loads(script.string or "{}")
            except json.JSONDecodeError:
                print("    failed to parse")
                continue
            if isinstance(data, dict):
                print(f"    @type: {data.get('@type')}")
                for key in ("title", "hiringOrganization", "jobLocation",
                           "datePosted", "validThrough", "description",
                           "employmentType", "baseSalary"):
                    if key in data:
                        v = data[key]
                        if isinstance(v, (dict, list)):
                            s = json.dumps(v, indent=2)
                            if len(s) > 300:
                                s = s[:300] + "  ...(trim)"
                            print(f"    {key}:")
                            for line in s.splitlines():
                                print(f"      {line}")
                        elif isinstance(v, str) and len(v) > 200:
                            print(f"    {key}: {v[:200]!r}...(trim)")
                        else:
                            print(f"    {key}: {v!r}")
    else:
        print("  no JSON-LD blocks found")

    # 2) Common selectors for charity / org name on charity-job sites.
    print()
    print("=== Strategy 2: Common selectors for charity / employer / recruiter ===")
    selectors = [
        ".recruiter-name", ".company-name", ".organisation-name",
        ".employer-name", ".job-recruiter", ".product-recruiter",
        ".recruiter-info h1", ".recruiter-info h2",
        "[itemprop='hiringOrganization']",
        "h1.product-title", "h2.product-title",
        ".product-recruiter-name",
        ".job-employer", ".employer",
        ".recruiter", ".employer-info",
        ".company", ".company-info",
    ]
    for sel in selectors:
        elements = soup.select(sel)
        if elements:
            print(f"  {sel}:")
            for el in elements[:2]:
                text = el.get_text(separator=" ", strip=True)[:120]
                if text:
                    print(f"    -> {text!r}")

    # 3) Common selectors for description.
    print()
    print("=== Strategy 3: Common selectors for description ===")
    desc_selectors = [
        ".job-description", ".product-description", ".description-content",
        ".job-content", "[itemprop='description']", ".description",
        ".job-detail-content", ".product-details", ".product-detail",
        "#description", "#job-description",
    ]
    for sel in desc_selectors:
        elements = soup.select(sel)
        if elements:
            text = elements[0].get_text(separator=" ", strip=True)[:200]
            if len(text) > 50:
                print(f"  {sel}: {text!r}...")

    # 4) Major heading tags — h1/h2 — to spot the charity name by
    # eye if it's prominently displayed.
    print()
    print("=== Strategy 4: All h1/h2 headings on the page ===")
    for h in soup.find_all(["h1", "h2"])[:20]:
        text = h.get_text(strip=True)[:120]
        cls = h.get("class") or []
        if text:
            print(f"  <{h.name} class={cls}>: {text!r}")

    # 5) Save full HTML for hand inspection.
    out_path = Path("outputs/thirdsector_detail_sample.html")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    print()
    print(f"=== Full detail HTML saved to {out_path} ({len(html):,} chars) ===")
    print("    Open it in VS Code if no strategy hit — we can find the markup by eye.")


if __name__ == "__main__":
    main()
