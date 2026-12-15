"""
Load and normalise the Scottish Charity Register (OSCR) into the same
shape as our CCEW filter output, so `filter_charities.py` can build a
single unified shortlist that spans both registers.

OSCR publishes a free daily CSV at:
    https://www.oscr.org.uk/about-charities/search-the-register/charity-register-download/

The download requires terms-acceptance so the CSV is fetched manually
and saved to `data/raw/oscr/CharityExport-<DD-MMM-YYYY>.csv`. This
module reads the most recent file from that directory.

Schema mapping (OSCR column → shared column):
    Charity Number              → registered_charity_number  (e.g. "SC012345")
    Charity Name                → charity_name
    Postcode                    → charity_contact_postcode
    Website                     → charity_contact_web
    Most recent year income     → latest_income
    Most recent year expenditure → latest_expenditure
    Registered Date             → date_of_registration

OSCR-specific fields kept for filtering:
    Charity Status              → "Active" / "Not Submitted" / "Not Monitored"
    Main Operating Location     → e.g. "City of Edinburgh", "Glasgow City"
    Geographical Spread         → e.g. "Operations cover all or most of Scotland"

Cause classification: OSCR doesn't have CCEW's structured What/Who codes.
We rely on name-keyword matching (same `NAME_KEYWORDS_RE` regex used
for CCEW's named shortlist) — if a charity has "music" / "theatre" /
"arts" in its name and operates in Robin's reachable Scotland, it's
a candidate.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import pandas as pd

# -----------------------------------------------------------
# Geography rules for OSCR (separate from CCEW because OSCR uses
# different field shapes).
# -----------------------------------------------------------

# Main Operating Location values that match Robin's reachable cities.
# Robin's brief lists Edinburgh as a Scotland city he'll travel to.
# Glasgow / Aberdeen / Highland etc. are NOT in his brief — those are
# excluded even though they're Scotland.
ROBIN_OSCR_LOCATIONS_RE = re.compile(
    r"\b(?:edinburgh)\b",
    re.IGNORECASE,
)

# Geographical Spread values that imply UK-wide or Scotland-wide reach
# — a charity with this spread likely runs board meetings remotely or
# in mixed locations, so reachable for a Surrey-based trustee.
OSCR_BROAD_SPREAD_VALUES = frozenset({
    "Operations cover all or most of Scotland",
    "Scotland and other parts of the UK",
    "UK and overseas",
})


# -----------------------------------------------------------
# Loader
# -----------------------------------------------------------

def find_latest_oscr_csv(oscr_dir: Path) -> Optional[Path]:
    """Return the most recently-modified CharityExport-*.csv in `oscr_dir`,
    or None if no such file exists.

    We expect filenames like `CharityExport-02-May-2026.csv` from OSCR's
    download. Multiple files can sit alongside (older snapshots) — we
    pick the newest by mtime so re-runs use the latest data.
    """
    if not oscr_dir.exists():
        return None
    candidates = sorted(
        oscr_dir.glob("CharityExport-*.csv"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def load_oscr_csv(path: Path) -> pd.DataFrame:
    """Read an OSCR CharityExport CSV and normalise to shared schema.

    Returns a DataFrame with the same column names CCEW filtering uses
    (registered_charity_number, charity_name, latest_income, etc.) plus
    a few OSCR-specific columns kept for the geography filter:
    `oscr_main_operating_location`, `oscr_geographical_spread`,
    `oscr_status`. A `register_source` column is added with value "OSCR"
    so downstream code can tell which register a row came from.
    """
    raw = pd.read_csv(path, dtype=str)

    income = pd.to_numeric(raw["Most recent year income"], errors="coerce")
    expenditure = pd.to_numeric(raw["Most recent year expenditure"], errors="coerce")

    return pd.DataFrame({
        "registered_charity_number": raw["Charity Number"],
        "charity_name": raw["Charity Name"],
        "charity_contact_postcode": raw["Postcode"],
        "charity_contact_web": raw["Website"],
        "latest_income": income,
        "latest_expenditure": expenditure,
        "date_of_registration": raw["Registered Date"],
        "register_source": "OSCR",
        # OSCR-specific fields used by the filter pipeline
        "oscr_main_operating_location": raw["Main Operating Location"].fillna(""),
        "oscr_geographical_spread": raw["Geographical Spread"].fillna(""),
        "oscr_status": raw["Charity Status"].fillna(""),
    })


# -----------------------------------------------------------
# Filter pipeline
# -----------------------------------------------------------

def filter_oscr_for_candidate(
    df: pd.DataFrame,
    *,
    income_cap: int,
    name_keywords_re: re.Pattern,
    geo_keywords_re: Optional[re.Pattern] = None,
    locations_re: re.Pattern = ROBIN_OSCR_LOCATIONS_RE,
    broad_spread_values: frozenset = OSCR_BROAD_SPREAD_VALUES,
) -> pd.DataFrame:
    """Apply candidate-relevance filters to a normalised OSCR DataFrame.

    Steps (mirror CCEW where possible):
    1. Active charities only — drops "Not Submitted" / "Not Monitored".
    2. Income cap — drops charities with `latest_income >= income_cap`.
       NaN income (charity hasn't filed yet) is kept, matching CCEW
       behaviour.
    3. Geography — keep only charities whose Main Operating Location
       matches one of the candidate's reachable Scottish cities, OR
       whose Geographical Spread is broad enough (UK-wide / Scotland-
       wide) that they're likely reachable from anywhere in the UK.
    4. Name keyword — same regex as CCEW's named shortlist. Catches
       performing-arts charities by name (theatre, music, choir,
       arts, festival, etc.).

    Returns a DataFrame with only the rows that pass all four checks,
    columns trimmed to the shared schema.
    """
    # Step 1 — active only
    df = df[df["oscr_status"] == "Active"].copy()

    # Step 2 — income cap (NaN treated as < cap, same as CCEW)
    df = df[df["latest_income"].fillna(0) < income_cap]

    # Step 3 — geography
    # NEW PATH (21 May 2026, task #139): if the caller passes
    # `geo_keywords_re` (the candidate's actual geography regex from
    # their brief), match against an OSCR haystack of location +
    # spread fields. This is the canonical pattern, mirroring CCNI
    # — it lets a London/Essex-only candidate correctly drop ALL
    # Scottish charities (including UK-wide-spread Scottish ones
    # that the legacy path was leaking through).
    #
    # LEGACY PATH: hardcoded `locations_re` (default = Robin's
    # Edinburgh) + hardcoded broad-spread values. Preserved so the
    # existing tests in test_oscr_loader.py still pass without
    # rewriting them; callers in production (filter_charities.py)
    # now pass `geo_keywords_re` and take the new path.
    if geo_keywords_re is not None:
        haystack = (
            df["oscr_main_operating_location"].fillna("")
            + " | "
            + df["oscr_geographical_spread"].fillna("")
        )
        df = df[
            haystack.str.contains(geo_keywords_re, regex=True, na=False)
        ]
    else:
        matches_location = df["oscr_main_operating_location"].str.contains(
            locations_re, regex=True, na=False
        )
        matches_spread = df["oscr_geographical_spread"].isin(
            broad_spread_values
        )
        df = df[matches_location | matches_spread]

    # Step 4 — name keyword
    name_match = df["charity_name"].fillna("").str.contains(
        name_keywords_re, regex=True
    )
    df = df[name_match]

    # Trim to shared schema columns (drop OSCR-specific helpers used
    # only for filtering — register_source stays for transparency).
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
