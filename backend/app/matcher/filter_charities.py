"""
Filter the UK Charity Commission register to a candidate-relevant shortlist.

For Milestone 0 this is hardcoded to Robin's profile:
- Cause:        What=109 (Arts/culture/heritage/science) ∩ Who=201 (Children/young people)
- Name pass:    keywords for performing arts (theatre, music, drama, dance, etc.)
                used to narrow the broad "Arts/culture/heritage/science" bucket
- Geography:    South East England + cities he'll travel to (Birmingham, Leeds,
                Manchester, Edinburgh) + UK-wide / England-wide entries
- Income rule:  REMOVED 2026-05-21 at researcher request (task #129).
                Previously: latest_income < £1M. The researcher reported
                missing roles she'd want at larger charities, so the cap
                is now disabled across CCEW/OSCR/CCNI. The plumbing is
                kept in place via a sentinel INCOME_CAP value so we can
                re-enable a real cap without code changes if needed.
- Status:       active charities only (excludes "Removed" / similar)
- Linked:       main charity entries only (linked_charity_number == 0)

Inputs:  data/raw/publicextract.{charity,charity_classification,charity_area_of_operation}.json
Outputs: outputs/robin_shortlist_full.csv    (cause ∩ geography ∩ income, no name filter)
         outputs/robin_shortlist_named.csv   (the above ∩ performing-arts name keyword)

The "named" file is the recommended starting set for M0 — it's the high-precision
list whose websites Claude will then scan for vacancy evidence in M0 Part 3.
The "full" file is kept for visibility in case the keyword pass is too strict.
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
from ccni_loader import (
    filter_ccni_for_candidate,
    find_latest_ccni_csv,
    load_ccni_csv,
)
from oscr_loader import (
    filter_oscr_for_candidate,
    find_latest_oscr_csv,
    load_oscr_csv,
)

# -----------------------------------------------------------
# Filter configuration
# -----------------------------------------------------------

# Anchored to __file__ so the subprocess's CWD doesn't matter.
# Dev: Path("data/raw") worked because the wrapper set cwd=PROJECT_ROOT.
# Prod (Fly): the wrapper subprocess inherits uvicorn's CWD (/app)
# but the chain of subprocess spawns can lose that, so the absolute
# anchor is the safer pattern (same as advertised_run_status.py +
# match_run_status.py after the 13 May fix).
DATA_DIR = (
    Path(__file__).resolve().parent.parent.parent.parent / "data" / "raw"
)
OUTPUT_DIR = Path("outputs")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Income cap REMOVED 2026-05-21 at researcher request (task #129).
# She was seeing roles she'd want at larger charities being filtered
# out by the £1M rule. Set to a sentinel value (effectively infinite)
# rather than ripping the parameter out of OSCR/CCNI loaders +
# charity_register_sql._income_cap() — keeps all the plumbing intact
# and means re-enabling a real cap is a one-line revert.
# Original value was 1_000_000 (£1M).
INCOME_CAP = 10**12  # £1 trillion — effectively no cap

# Maximum shortlist size sent forward to scanning + Sonnet scoring
# (task #135, 21 May 2026). Required because #129 removed the £1M
# income cap which previously kept shortlists implicitly small
# (~1500-2500). Without it, broad briefs (e.g. "asthma OR lupus OR
# heart OR mental health") balloon to 12K+ which makes runs
# unaffordably expensive AND turns "Score" into a 2.5-hour scan
# that scares researchers off the feature.
#
# Charities are scored by keyword density against the candidate
# brief (more matches = more relevant), sorted high->low, and the
# top MAX_SHORTLIST_SIZE are kept. Jane Doe keeps the "see larger
# charities" win from #129 — they just have to be relevant.
#
# Override per-deploy via env var (e.g. for a wider sweep):
#   fly secrets set UNADV_MAX_SHORTLIST=5000 -a step-on-board-api
# Dropped from 2000 -> 500 on 21 May 2026 evening after the
# £20-of-Sonnet runaway on Ashleigh: 2000 was still producing
# ~£30-50 cost per fresh-candidate scan on broad briefs. The
# relevance scoring keeps the top-N most-relevant charities, so
# dropping to 500 cuts the long tail (charities with single
# keyword mentions that Sonnet would score 2-4/10 anyway) while
# preserving the multi-keyword high-density matches that score
# 7-10/10. ~10x cost reduction with minimal quality impact.
MAX_SHORTLIST_SIZE = int(os.environ.get("UNADV_MAX_SHORTLIST", "500"))

WHAT_CODE_ARTS = 109   # Arts/culture/heritage/science
WHO_CODE_YOUNG = 201   # Children/young people

# Per-candidate name + geo keyword regexes are read from the
# candidate dict at runtime (see `_compile_filters_for`). This lets
# the same filter pipeline serve any candidate without code edits.
# `ROBIN['matcher']['shortlist_filter']` is the canonical
# performing-arts pattern set; other built-ins (Casey's
# cyber-security version) live alongside it in `main.py`, and
# researcher-created candidates carry their own pattern sets in
# the `matcher_profile_json` DB column.
def _compile_filters_for(candidate: dict) -> tuple[re.Pattern, re.Pattern]:
    """Compile a candidate's `shortlist_filter` regexes for the
    register-wide name + geography filter passes. Returns
    (name_keywords_re, geo_keywords_re).

    The filter regex strings on the candidate dict use non-capturing
    groups `(?:...)` because pandas .str.contains(regex=True) warns
    about capturing groups (treats it as a hint to use str.extract).
    """
    sf = candidate["matcher"]["shortlist_filter"]
    return (
        re.compile(sf["name_keywords"], re.IGNORECASE),
        re.compile(sf["geo_keywords"], re.IGNORECASE),
    )


# Default patterns — Robin. Bound at module-import for back-compat
# with anything that imports the old constants by name (the tests
# don't, but other matcher modules historically have).
from main import ROBIN  # noqa: E402

NAME_KEYWORDS_RE, GEO_KEYWORDS_RE = _compile_filters_for(ROBIN)


# -----------------------------------------------------------
# Helpers
# -----------------------------------------------------------

# When converting parsed records into a DataFrame, do it in batches
# of this many rows. The main register has ~400k records × 34
# columns and pandas needs a single contiguous allocation per
# column when given the full list at once — ~108MB, which can fail
# with `numpy._core._exceptions._ArrayMemoryError` on machines with
# moderate memory pressure (uvicorn + Next.js + browser + matcher
# subprocess all competing).
#
# Dropped from 50_000 → 10_000 after Eoin's local Windows machine
# OOM'd with multiple matcher zombies competing for fragmented heap.
# Smaller chunks reduce peak numpy allocation per dict→DataFrame
# step (~3MB vs ~14MB), letting fragmented Windows heaps accept
# the allocation. Cost: ~5× more chunks to concatenate at the end —
# negligible (~200ms additional latency on the full register load).
# Win: matcher actually runs to completion on memory-constrained
# environments including the 1GB Fly machine.
_DATAFRAME_CHUNK_SIZE = 10_000


def load_json_array(path: Path) -> pd.DataFrame:
    """Load a Charity Commission publicextract .json file into a DataFrame.

    The Charity Commission's publicextract files are JSON arrays formatted
    with one record per line — e.g.:

        [{"organisation_number":1,...}
        ,{"organisation_number":2,...}
        ,{"organisation_number":3,...}
        ]

    We exploit that format and parse one record per line. This is far more
    memory-friendly than loading the whole file as a single JSON string,
    and avoids stdlib `json` failing mid-file on 'Unterminated string'
    errors that have been seen on the larger files.
    """
    size_mb = path.stat().st_size / 1024 / 1024
    print(f"  Reading {path.name} ({size_mb:.1f} MB)...")

    chunks: list[pd.DataFrame] = []
    batch: list[dict] = []
    n_total = 0

    def _flush_batch() -> None:
        nonlocal batch
        if batch:
            chunks.append(pd.DataFrame(batch))
            batch = []

    with open(path, "r", encoding="utf-8-sig") as fh:
        for line in fh:
            stripped = line.strip()
            # Skip the array open/close on their own lines, plus any blanks.
            if not stripped or stripped == "[" or stripped == "]":
                continue
            # Each record line either starts with '[{' (very first record)
            # or ',{' (every subsequent record). Strip that single leading char
            # and any trailing comma before parsing.
            if stripped[0] in "[,":
                stripped = stripped[1:]
            if stripped.endswith(","):
                stripped = stripped[:-1]
            if not stripped:
                continue
            batch.append(json.loads(stripped))
            n_total += 1
            if len(batch) >= _DATAFRAME_CHUNK_SIZE:
                _flush_batch()

    _flush_batch()

    print(f"    {n_total:,} rows loaded")

    if not chunks:
        return pd.DataFrame()
    return pd.concat(chunks, ignore_index=True, copy=False)


def banner(text: str) -> None:
    print("\n" + "=" * 70)
    print(text)
    print("=" * 70)


# -----------------------------------------------------------
# Data freshness check
# -----------------------------------------------------------

# How old the Charity Commission data can be before we shout about it.
# CCEW publishes weekly (typically Thursdays), so 14 days is two cycles —
# enough headroom to avoid noise during development, tight enough to flag
# genuinely stale data before researchers act on a result.
DATA_FRESHNESS_WARN_DAYS = 14


def check_data_freshness() -> None:
    """Print a warning if the Charity Commission data files are stale.

    Doesn't block — researchers may legitimately want to re-run on
    existing data — but shouts loudly enough that nobody handles a
    weeks-old result without knowing.
    """
    files = sorted(DATA_DIR.glob("publicextract.*.json"))
    if not files:
        print("[freshness] no data files found in", DATA_DIR)
        print("[freshness] run `python src/download_register.py` first.")
        return

    oldest_mtime = min(f.stat().st_mtime for f in files)
    age_days = (datetime.now().timestamp() - oldest_mtime) / 86400

    print(f"[freshness] data files in {DATA_DIR}: oldest = {age_days:.1f} days old")
    if age_days > DATA_FRESHNESS_WARN_DAYS:
        print(f"[freshness] ⚠️  data is older than {DATA_FRESHNESS_WARN_DAYS} days.")
        print("[freshness] Charity Commission publishes weekly — re-run "
              "`python src/download_register.py` for fresh data.")
    else:
        print(f"[freshness] ✓  within the {DATA_FRESHNESS_WARN_DAYS}-day window.")


# -----------------------------------------------------------
# Relevance scoring + shortlist truncation (task #135)
# -----------------------------------------------------------

def score_relevance(row: dict, name_re: "re.Pattern | None") -> int:
    """Return a relevance score for one charity row.

    Cheap heuristic — counts brief-keyword hits in `charity_name`
    (weighted 3x) plus hits in `charity_activities` (1x, capped
    at 5 to avoid one-paragraph-of-keyword-spam dominating), plus
    a +5 per UNIQUE keyword matched anywhere (rewards breadth).
    Returns 0 if `name_re` is None — caller will get SQL-ordering
    fallback when no keyword filter is configured.

    Used by truncate_shortlist_by_relevance to rank a SQL shortlist
    before truncating to MAX_SHORTLIST_SIZE.
    """
    if name_re is None:
        return 0

    name = row.get("charity_name") or ""
    activities = row.get("charity_activities") or ""

    name_matches = name_re.findall(name)
    activities_matches = name_re.findall(activities)
    activities_score = min(len(activities_matches), 5)

    # Lowercase normalisation because the regex is IGNORECASE.
    unique = {m.lower() for m in name_matches + activities_matches}
    return len(name_matches) * 3 + activities_score + len(unique) * 5


def truncate_shortlist_by_relevance(
    rows: list[dict],
    name_re: "re.Pattern | None",
    max_size: int = MAX_SHORTLIST_SIZE,
) -> tuple[list[dict], int]:
    """Sort `rows` by relevance score (desc) and keep the top
    `max_size`. Returns (truncated_rows, original_size).

    No-op when len(rows) <= max_size, saving the sort pass.
    """
    original_size = len(rows)
    if original_size <= max_size:
        return rows, original_size

    scored = [(score_relevance(r, name_re), r) for r in rows]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [r for _, r in scored[:max_size]], original_size


# -----------------------------------------------------------
# Main filter pipeline
# -----------------------------------------------------------

def main() -> None:
    import argparse  # local import — keeps the module's existing

    # imports stable for any external caller
    from main import get_candidate, list_candidate_ids  # noqa: E402

    # Status writer for the live status file the API + frontend poll.
    from match_run_status import (  # noqa: E402
        mark_started,
    )

    parser = argparse.ArgumentParser(
        description="Filter UK charity registers down to a per-candidate shortlist.",
    )
    parser.add_argument(
        "--candidate",
        default="robin",
        choices=list_candidate_ids(),
        help=(
            "Candidate ID to filter for. Reads keyword filters from the "
            "candidate's matcher.shortlist_filter block in main.py and "
            "writes outputs/{id}_shortlist_named.csv. Default: robin."
        ),
    )
    args = parser.parse_args()

    candidate = get_candidate(args.candidate)
    name_re, geo_re = _compile_filters_for(candidate)
    classifications = (
        candidate["matcher"]["shortlist_filter"].get("classifications") or []
    )

    mark_started(
        args.candidate,
        status="filtering",
        stage_label="Filtering UK charity registers",
    )

    banner(f"FILTER CHARITY REGISTER FOR {candidate['name'].upper()}")

    check_data_freshness()

    # 1-4. CCEW filter — Postgres-backed (task #96, 20 May 2026).
    # Replaces the previous pandas pipeline (load 1.1 GB JSON, filter
    # via .isin / .str.contains across multiple DataFrames) with one
    # SQL query. Same logical result, ~5 sec instead of 1-3 min,
    # peak memory in tens of MB instead of ~1.7 GB.
    #
    # Falls back to the legacy pandas path automatically if the
    # charity_register table is empty (e.g. local dev without the
    # ingest having run yet). The fallback path is preserved so
    # tests and local CLI runs still work without Postgres data.
    from charity_register_sql import (
        is_register_loaded,
        query_ccew_full_shortlist,
        query_ccew_named_shortlist,
    )

    # Task #93 — ensure CCEW is populated before the loaded check. On a
    # fresh production deploy the table starts empty and the boot-time
    # bootstrap thread may still be running. This call joins on the
    # same threading.Lock and returns once data is loaded. No-op
    # (~1 ms) on every subsequent run where the table is already
    # populated, so the cost is paid exactly once per fresh deploy.
    try:
        from register_bootstrap import bootstrap_ccew_if_needed
        bootstrap_ccew_if_needed()
    except Exception as e:
        # Don't crash the matcher if the bootstrap module itself blows
        # up — fall through to is_register_loaded() which will return
        # False and the pandas fallback below will try to read JSON
        # files directly. If JSON also isn't on disk that will fail
        # loudly, which is the right signal to the researcher.
        print(f"[register_bootstrap] failed: {type(e).__name__}: {e}")

    if is_register_loaded():
        print("\n[1/6] CCEW shortlist via Postgres (charity_register tables)")
        full_rows = query_ccew_full_shortlist(
            geo_regex=geo_re,
            classifications=classifications,
            register_source="CCEW",
        )
        named_rows = query_ccew_named_shortlist(
            name_regex=name_re,
            geo_regex=geo_re,
            classifications=classifications,
            register_source="CCEW",
        )
        print(f"    CCEW full shortlist (cause + geo + income): {len(full_rows):,}")
        print(
            f"    CCEW named shortlist (+ candidate name/activities "
            f"keywords): {len(named_rows):,}"
        )

        # Task #135 — truncate the named shortlist to the top
        # MAX_SHORTLIST_SIZE most relevant rows. Required after #129
        # removed the £1M income cap. Without truncation, broad
        # briefs yield 10K+ shortlists which cost ~£25 per run and
        # take 2.5+ hours to scan.
        named_rows, pre_truncation = truncate_shortlist_by_relevance(
            named_rows, name_re=name_re,
        )
        if len(named_rows) < pre_truncation:
            print(
                f"    After #135 relevance truncation: "
                f"{len(named_rows):,} (kept top {MAX_SHORTLIST_SIZE:,} of "
                f"{pre_truncation:,} — see UNADV_MAX_SHORTLIST env var)"
            )
        # Convert to pandas DataFrames so downstream code (CSV writers,
        # OSCR/CCNI merge, etc.) sees the same shape as before.
        final = pd.DataFrame(full_rows)
        named_ccew = pd.DataFrame(named_rows)
        # The CSV writer expects these columns to exist even if empty —
        # add any missing optional columns so .to_csv doesn\'t KeyError.
        for col in (
            "charity_contact_postcode", "latest_expenditure",
            "date_of_registration",
        ):
            if col not in final.columns:
                final[col] = None
            if col not in named_ccew.columns:
                named_ccew[col] = None
        if "register_source" not in final.columns:
            final["register_source"] = "CCEW"
        if "register_source" not in named_ccew.columns:
            named_ccew["register_source"] = "CCEW"
    else:
        # Legacy pandas path — kept for local dev / test scenarios
        # where the charity_register table hasn\'t been populated.
        # In production this branch should never execute; if it does,
        # check that the ingest script ran successfully.
        print("\n[1/6] CCEW shortlist via pandas (charity_register table empty)")
        print("    (run scripts/import_charity_register.py to enable SQL path)")
        charities = load_json_array(DATA_DIR / "publicextract.charity.json")
        charities = charities[charities["linked_charity_number"] == 0]
        print(f"    After main-charity-only filter: {len(charities):,}")
        charities = charities[charities["charity_registration_status"] != "Removed"]
        print(f"    After active-only filter: {len(charities):,}")
        income = pd.to_numeric(charities["latest_income"], errors="coerce")
        charities = charities[income.fillna(0) < INCOME_CAP]
        if INCOME_CAP >= 10**12:
            # Sentinel value — cap is disabled (see task #129). Log
            # this explicitly rather than printing the misleading
            # "After income < £1,000,000,000,000".
            print("    Income cap: DISABLED (researcher request, task #129)")
        else:
            print(f"    After income < £{INCOME_CAP:,}: {len(charities):,}")
        candidate_ids = set(charities["registered_charity_number"])

        if classifications:
            print(f"\n[2/6] Classification intersection ({len(classifications)} codes)")
            classifications_df = load_json_array(
                DATA_DIR / "publicextract.charity_classification.json"
            )
            sets: list[set] = []
            for spec in classifications:
                ctype = spec["type"]
                ccode = spec["code"]
                ids = set(
                    classifications_df.loc[
                        (classifications_df["classification_type"] == ctype)
                        & (classifications_df["classification_code"] == ccode),
                        "registered_charity_number",
                    ]
                )
                print(f"    {ctype}={ccode}: {len(ids):,}")
                sets.append(ids)
            cause_match = set.intersection(*sets) if sets else set()
            print(f"    Intersection: {len(cause_match):,}")
            del classifications_df
            candidate_ids &= cause_match
            print(f"    Active+small ∩ classifications: {len(candidate_ids):,}")
        else:
            print("\n[2/6] Classification filter skipped (none configured)")

        print("\n[3/6] Geography filter (SE England + travel cities + UK-wide)")
        aoo = load_json_array(DATA_DIR / "publicextract.charity_area_of_operation.json")
        geo_match_mask = (
            aoo["geographic_area_description"]
            .fillna("")
            .str.contains(geo_re, regex=True)
        )
        geo_charities = set(aoo.loc[geo_match_mask, "registered_charity_number"])
        print(f"    Charities with a matching area entry: {len(geo_charities):,}")
        del aoo
        candidate_ids &= geo_charities
        print(f"    Active+small ∩ cause ∩ geography: {len(candidate_ids):,}")

        print("\n[4/6] Building CCEW shortlists")
        final = charities[charities["registered_charity_number"].isin(candidate_ids)].copy()
        final["register_source"] = "CCEW"
        name_match_n = final["charity_name"].fillna("").str.contains(name_re, regex=True)
        name_match_a = final["charity_activities"].fillna("").str.contains(name_re, regex=True)
        name_match = name_match_n | name_match_a
        named_ccew = final[name_match].copy()
        print(f"    CCEW full shortlist (cause + geo + income): {len(final):,}")
        print(
            f"    CCEW named shortlist (+ candidate name/activities "
            f"keywords): {len(named_ccew):,}"
        )

    # 5. OSCR (Scottish Charity Register) ---------------------------------
    print("\n[5/6] OSCR (Scottish Charity Register)")
    oscr_dir = DATA_DIR / "oscr"
    oscr_path = find_latest_oscr_csv(oscr_dir)
    named_oscr = pd.DataFrame(columns=named_ccew.columns)

    if oscr_path is None:
        print(f"    No OSCR CSV found in {oscr_dir} — skipping Scottish charities.")
        print("    Download from oscr.org.uk (see docs/sources.md) to enable.")
    else:
        print(f"    Reading {oscr_path.name}")
        oscr_raw = load_oscr_csv(oscr_path)
        print(f"    {len(oscr_raw):,} OSCR rows loaded")

        # Task #139 — pass the candidate's actual geo regex so OSCR
        # respects the candidate's geography rather than defaulting to
        # Robin's Edinburgh + UK-wide-spread hardcoded fallback.
        # Pre-fix, Ashleigh (London/Essex) was getting ~2,300 Scottish
        # UK-wide-spread charities polluting her shortlist.
        named_oscr = filter_oscr_for_candidate(
            oscr_raw,
            income_cap=INCOME_CAP,
            name_keywords_re=name_re,
            geo_keywords_re=geo_re,
        )
        print(f"    OSCR named shortlist (geo + name keyword): {len(named_oscr):,}")

    # 6. CCNI (Northern Ireland Charity Register) -------------------------
    print("\n[6/6] CCNI (Northern Ireland Charity Register)")
    ccni_dir = DATA_DIR / "ccni"
    ccni_path = find_latest_ccni_csv(ccni_dir)
    named_ccni = pd.DataFrame(columns=named_ccew.columns)

    if ccni_path is None:
        print(f"    No CCNI CSV found in {ccni_dir} — skipping NI charities.")
        print("    Download from opendatani.gov.uk (see docs/sources.md) to enable.")
    else:
        print(f"    Reading {ccni_path.name}")
        ccni_raw = load_ccni_csv(ccni_path)
        print(f"    {len(ccni_raw):,} CCNI rows loaded")

        named_ccni = filter_ccni_for_candidate(
            ccni_raw,
            income_cap=INCOME_CAP,
            name_keywords_re=name_re,
            geo_keywords_re=geo_re,
        )
        print(f"    CCNI named shortlist (active + UK-wide + name keyword): {len(named_ccni):,}")

    # Combine and save outputs --------------------------------------------
    columns_to_save = [
        "registered_charity_number",
        "charity_name",
        "charity_contact_postcode",
        "charity_contact_web",
        "latest_income",
        "latest_expenditure",
        "date_of_registration",
        "register_source",
    ]
    full_present = [c for c in columns_to_save if c in final.columns]
    named_present = [c for c in columns_to_save if c in named_ccew.columns]

    # Full shortlist is CCEW-only (no name keyword applied) — used for
    # visibility into what the keyword filter is dropping. OSCR isn't
    # added here because we don't have the equivalent "no-name-filter"
    # baseline for it (cause classification comes from name).
    full_path = OUTPUT_DIR / f"{args.candidate}_shortlist_full.csv"
    final[full_present].to_csv(full_path, index=False)

    # Named shortlist combines all three registers — this is the matcher's input.
    named_combined = pd.concat(
        [named_ccew[named_present], named_oscr[named_present], named_ccni[named_present]],
        ignore_index=True,
    )
    named_path = OUTPUT_DIR / f"{args.candidate}_shortlist_named.csv"
    named_combined.to_csv(named_path, index=False)

    banner("DONE")
    print(f"Full shortlist (CCEW only):           {len(final):>6,} charities  →  {full_path}")
    print(f"Named shortlist (CCEW + OSCR + CCNI): {len(named_combined):>6,} charities  →  {named_path}")
    print(f"  ↳ CCEW: {len(named_ccew):,}")
    print(f"  ↳ OSCR: {len(named_oscr):,}")
    print(f"  ↳ CCNI: {len(named_ccni):,}")
    print()
    print(f"Recommended starting set for M0 Part 3: {named_path.name}")


if __name__ == "__main__":
    main()
