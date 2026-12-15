"""
Load and normalise the Northern Ireland Charity Register (CCNI) into
the same shape as our CCEW and OSCR filter outputs, so
`filter_charities.py` can build a single unified shortlist that spans
all three UK registers.

CCNI publishes a free CSV at:
    https://www.opendatani.gov.uk/dataset/register-of-charities

The download requires no auth but isn't a stable URL — the user grabs
the latest file via browser and saves it to `data/raw/ccni/`. This
module reads the most recent `charitydetails_*.csv` from there.

Schema mapping (CCNI column → shared column):
    Reg charity number      → registered_charity_number  (e.g. 100002)
    Charity name            → charity_name
    Date registered         → date_of_registration
    Total income            → latest_income
    Total spending          → latest_expenditure
    Public address          → charity_contact_postcode (extracted from address)
    Website                 → charity_contact_web
    Status                  → ccni_status
    What the charity does   → kept for geography text-matching
    How the charity works   → kept for geography text-matching
    Charitable purposes     → kept for geography text-matching

Geography handling differs from CCEW/OSCR: CCNI doesn't have a
structured area-of-operation field, so we build a haystack from the
address + activity-text fields and check it against the same
GEO_KEYWORDS_RE the rest of the pipeline uses. For Robin this means:

- Belfast-only charity: haystack mentions "Belfast" but no match
  in his regex → excluded ✓
- UK-wide NI-registered charity: haystack mentions "throughout UK"
  or "United Kingdom" → included ✓
- Future candidate with Belfast in their brief: regex updated, the
  same Belfast charity now matches → included automatically.

Because Robin's brief lists no NI cities, expected CCNI yield for
him is near zero — but the infrastructure is in place for the next
candidate, and that's the point.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import pandas as pd

# CCNI status values that indicate an active charity. The dataset
# includes a few flavours of "Received" (on time / late / etc.) plus
# some that should be excluded.
CCNI_ACTIVE_STATUSES = frozenset({
    "Received: on time",
    "Received: late",
    "Received",
})


# UK postcode regex — used to extract the postcode from the Public
# address field, which is a single comma-separated string.
_POSTCODE_RE = re.compile(
    r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b",
    re.IGNORECASE,
)


def find_latest_ccni_csv(ccni_dir: Path) -> Optional[Path]:
    """Return the most recently-modified charitydetails_*.csv in
    `ccni_dir`, or None if no such file exists.

    Open Data NI's CSV is named `charitydetails_<timestamp>.csv` —
    e.g. `charitydetails_2026_05_02_15_18_53.csv`. Multiple snapshots
    can sit side by side; we pick the newest by mtime.
    """
    if not ccni_dir.exists():
        return None
    candidates = sorted(
        ccni_dir.glob("charitydetails_*.csv"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def _extract_postcode(address: Optional[str]) -> Optional[str]:
    """Pull the UK postcode from a free-text address string, or None."""
    if not address or not isinstance(address, str):
        return None
    m = _POSTCODE_RE.search(address)
    return m.group(1).upper() if m else None


def load_ccni_csv(path: Path) -> pd.DataFrame:
    """Read a CCNI charitydetails CSV and normalise to shared schema.

    Returns a DataFrame with the standard shared columns
    (registered_charity_number, charity_name, latest_income, etc.) plus
    CCNI-specific helper columns kept for geography matching:
    `ccni_geography_haystack` (a concatenated string of address +
    activity text), `ccni_status`. A `register_source` column is added
    with value "CCNI" so downstream code can tell which register a row
    came from.
    """
    raw = pd.read_csv(path, dtype=str)

    income = pd.to_numeric(raw["Total income"], errors="coerce")
    expenditure = pd.to_numeric(raw["Total spending"], errors="coerce")

    # Build a single haystack string per charity for geography matching.
    # Concatenates the address with the three activity-text fields so
    # GEO_KEYWORDS_RE can be applied uniformly. Each field is coerced
    # to "" if NaN/None so the join doesn't blow up on missing values
    # (NaN is truthy in Python — `nan or ""` returns nan, not "").
    def haystack(row: pd.Series) -> str:
        parts = [
            row.get("Public address"),
            row.get("What the charity does"),
            row.get("How the charity works"),
            row.get("Charitable purposes"),
        ]
        return " | ".join(
            "" if (p is None or (isinstance(p, float) and pd.isna(p))) else str(p)
            for p in parts
        )

    return pd.DataFrame({
        "registered_charity_number": raw["Reg charity number"],
        "charity_name": raw["Charity name"],
        "charity_contact_postcode": raw["Public address"].apply(_extract_postcode),
        "charity_contact_web": raw["Website"],
        "latest_income": income,
        "latest_expenditure": expenditure,
        "date_of_registration": raw["Date registered"],
        "register_source": "CCNI",
        # CCNI-specific fields used by the filter pipeline
        "ccni_status": raw["Status"].fillna(""),
        "ccni_geography_haystack": raw.apply(haystack, axis=1),
    })


def filter_ccni_for_candidate(
    df: pd.DataFrame,
    *,
    income_cap: int,
    name_keywords_re: re.Pattern,
    geo_keywords_re: re.Pattern,
    active_statuses: frozenset = CCNI_ACTIVE_STATUSES,
) -> pd.DataFrame:
    """Apply candidate-relevance filters to a normalised CCNI DataFrame.

    Steps (mirror CCEW/OSCR where possible):
    1. Active charities only — filtered by status string membership.
    2. Income cap — drops charities with `latest_income >= income_cap`.
       NaN income is kept (newly registered, mirrors CCEW/OSCR).
    3. Geography — apply `geo_keywords_re` against the concatenated
       haystack (address + activity text). For a candidate whose brief
       excludes NI cities, this correctly drops Belfast-only charities
       while keeping NI-registered UK-wide charities.
    4. Name keyword — same regex as CCEW's named shortlist and OSCR's
       filter.

    Returns a DataFrame with only the rows that pass all four checks,
    columns trimmed to the shared schema.
    """
    # Step 1 — active status
    df = df[df["ccni_status"].isin(active_statuses)].copy()

    # Step 2 — income cap (NaN treated as < cap, mirror CCEW)
    df = df[df["latest_income"].fillna(0) < income_cap]

    # Step 3 — geography. Match GEO_KEYWORDS_RE against haystack.
    geo_match = df["ccni_geography_haystack"].str.contains(
        geo_keywords_re, regex=True, na=False
    )
    df = df[geo_match]

    # Step 4 — name keyword. Match against EITHER charity_name OR
    # the activity-text haystack (built in load_ccni_csv: address +
    # "What the charity does" + "How the charity works" +
    # "Charitable purposes"). Mirrors the CCEW name|activities
    # widening on 14 May 2026 — niche-domain candidates (cyber,
    # online safety) were getting near-zero NI hits because their
    # keywords never appear in registered charity NAMES, only in
    name_match_n = df["charity_name"].fillna("").str.contains(
        name_keywords_re, regex=True
    )
    name_match_a = df["ccni_geography_haystack"].fillna("").str.contains(
        name_keywords_re, regex=True
    )
    df = df[name_match_n | name_match_a]

    # Trim to shared schema columns
    shared_cols = [
        "registered_charity_number",
        "charity_name",
        "charity_contact_postcode",
        "charity_contact_web",
        "latest_income",
        "latest_expenditure",
        "date_of_registration",
        "register_source",
    ]
    return df[shared_cols].copy()
