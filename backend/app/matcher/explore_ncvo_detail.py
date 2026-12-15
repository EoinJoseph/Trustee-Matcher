"""
One-off discovery: fetch one NCVO role detail page and find where
the location lives in the markup.

NCVO listing cards don't expose location — only the detail page
does. To improve the geography filter on NCVO matches we need to
fetch the per-role detail page and extract the structured location
from there.

This script tries multiple strategies in order of reliability:
1. JSON-LD structured data (CharityJob is a Drupal site; their job
   pages often emit a JobPosting schema with jobLocation).
2. Common CSS selectors used by CharityJob templates.
3. Label-based extraction (look for elements containing "Location",
   "Where" etc and pull the adjacent value).
4. Save the full HTML to disk for manual inspection if all else
   fails.

Run:
    python src\\explore_ncvo_detail.py
"""

import json
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup
from website_scanner import _http_get

# Use the first role we already saw on the listings page. Pick one
# whose location we already know (Action for Stammering Children) so
# we can sanity-check the extraction against ground truth — they're
# London-based per their main website.
DETAIL_URL = (
    "https://jobs.ncvo.org.uk/Jobs/action-for-stammering-children/"
    "trustee/1065551?isVolunteerSearch=True"
)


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

    # 1) JSON-LD structured data — the gold standard if present.
    print("=== Strategy 1: JSON-LD structured data ===")
    jsonld_scripts = soup.find_all("script", type="application/ld+json")
    if jsonld_scripts:
        for i, script in enumerate(jsonld_scripts, start=1):
            print(f"\n  Block {i} ({len(script.string or ''):,} chars):")
            try:
                data = json.loads(script.string or "{}")
            except json.JSONDecodeError as e:
                print(f"    failed to parse: {e}")
                continue
            # Pretty-print just the top-level structure so we don't
            # flood the terminal.
            if isinstance(data, dict):
                print(f"    @type: {data.get('@type')}")
                for key in ("jobLocation", "hiringOrganization", "title",
                           "datePosted", "validThrough", "employmentType",
                           "industry", "baseSalary"):
                    if key in data:
                        value = data[key]
                        # Trim long nested structures
                        if isinstance(value, (dict, list)):
                            value_str = json.dumps(value, indent=2)
                            if len(value_str) > 400:
                                value_str = value_str[:400] + "  ...(truncated)"
                            print(f"    {key}:")
                            for line in value_str.splitlines():
                                print(f"      {line}")
                        else:
                            print(f"    {key}: {value!r}")
    else:
        print("  no JSON-LD blocks found")

    # 2) Common CSS selectors that CharityJob templates use.
    print()
    print("=== Strategy 2: Common location-related CSS selectors ===")
    selectors = [
        ".location",
        ".field-location",
        ".job-location",
        "[itemprop='jobLocation']",
        "[itemprop='addressLocality']",
        "[itemprop='addressRegion']",
        ".field--name-field-location",
        ".views-field-location",
        ".address",
        ".job-details .location",
        ".job-meta .location",
        ".job-info .location",
    ]
    for sel in selectors:
        elements = soup.select(sel)
        if elements:
            print(f"  {sel}:")
            for el in elements[:3]:
                txt = el.get_text(separator=" ", strip=True)[:120]
                print(f"    -> {txt!r}")

    # 3) Label-based extraction — look for elements whose text is
    # exactly or starts with "Location", "Region", "Where", and grab
    # the adjacent value.
    print()
    print("=== Strategy 3: Label-based ('Location:' / 'Where:' / 'Region:') ===")
    label_pattern = re.compile(r"^\s*(Location|Region|Where|Based\s+in|City|Town|Area)\s*[:\-]?\s*$", re.IGNORECASE)
    for el in soup.find_all(["dt", "th", "strong", "b", "span", "label", "h3", "h4", "p"]):
        text = el.get_text(strip=True)
        if not text or len(text) > 40:
            continue
        if label_pattern.match(text):
            # Try to find an adjacent value
            value = None
            # Sibling element
            sibling = el.find_next_sibling()
            if sibling:
                value = sibling.get_text(separator=" ", strip=True)
            # Or parent's next text
            if not value and el.parent:
                parent_text = el.parent.get_text(separator=" ", strip=True)
                value = parent_text.replace(text, "", 1).strip()

            if value:
                print(f"  <{el.name}> '{text}' -> {value[:120]!r}")

    # 4) Save full HTML to disk for manual inspection if needed.
    out_path = Path("outputs/ncvo_detail_sample.html")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    print()
    print(f"=== Full HTML saved to {out_path} ({len(html):,} chars) ===")
    print("    Open it in VS Code if none of the above strategies hit —")
    print("    we can spot the location markup by eye.")


if __name__ == "__main__":
    main()
