"""
Match orchestrator: the M0 endpoint that ties everything together.

For each charity in `outputs/robin_shortlist_named.csv` with a website
on file, the orchestrator:

1. Scans the charity's homepage + likely-relevant subpages
   (src/website_scanner.py).
2. Evaluates the scanned text for evidence of a real trustee vacancy
   (src/claude_evaluator.py — currently mock mode, swaps to live Claude
   once TU's Anthropic API key is set up).
3. Classifies any closing date Claude extracted (open / expired / no
   date / unparseable) so the researcher never sees a stale role
   without knowing it's stale.
4. Writes one row per charity to `outputs/robin_matches.csv` in
   TU's deliverable format.

Charities without a website on file are written to the output with a
`scan_error` of "no website on file" — they're not invisible, they're
just flagged for the researcher to handle differently.

Usage:

    # Quick test on the first 10 charities (recommended first run)
    python src\\match_charities.py --limit 10

    # Full sweep over all 827 named-shortlist charities
    python src\\match_charities.py

    # Live mode (once TU's Anthropic API account is set up)
    python src\\match_charities.py --mode live

    # Re-classify closing dates on an existing matches.csv WITHOUT
    # re-scanning anything (free, ~1 second). Use after pulling new
    # date-utils logic to clean up an old run.
    python src\\match_charities.py --reprocess
"""

import argparse
import csv
import os
import sys
import time
from pathlib import Path
from typing import Optional

import pandas as pd
from claude_evaluator import evaluate_charity
from date_utils import classify_closing_status
from eval_cache import (
    DEFAULT_CACHE_PATH,
    EvalCache,
    hash_brief,
    hash_content,
)
from main import get_candidate, list_candidate_ids
from match_run_status import (
    mark_completed,
    mark_failed,
    mark_progress,
    mark_started,
)
from website_scanner import scan_charity


def _shortlist_path_for(candidate_id: str) -> Path:
    return Path(f"outputs/{candidate_id}_shortlist_named.csv")


def _matches_path_for(candidate_id: str) -> Path:
    return Path(f"outputs/{candidate_id}_matches.csv")


# Default paths for the legacy single-candidate flow + helpers below
# (e.g. `reprocess_existing_csv`) that don't take a candidate argument
# yet. Anything that does take `--candidate` should use the helpers
# above rather than these constants.
SHORTLIST_PATH = _shortlist_path_for("robin")
MATCHES_PATH = _matches_path_for("robin")

# Output column order. Designed so a researcher opening the CSV in
# Excel sees the most important columns first (charity name, evidence
# verdict, the quote, then the supporting metadata).
OUTPUT_FIELDS = [
    "charity_name",
    "has_evidence",
    "evidence_quote",
    "evidence_url",
    "closing_date",
    "closing_status",
    "role_summary",
    "match_score",
    "match_rationale",
    # Task #169 — strength of vacancy evidence Sonnet found on the
    # charity site. Values: "live" / "implied" / "none" / blank for
    # legacy rows. Rendered as a chip on the unadvertised match card.
    "vacancy_evidence",
    "registered_charity_number",
    "charity_commission_url",
    "latest_income",
    "website",
    "reason_no_evidence",
    "scan_error",
    "mode",
]


def charity_commission_url(charity_number, register_source: str = "CCEW") -> str:
    """Public register URL for a charity, dispatched by which register it
    came from.

    - CCEW (England + Wales): integer charity number → register-of-charities.charitycommission.gov.uk
    - OSCR (Scotland): "SC012345"-shaped → oscr.org.uk lookup
    - CCNI (Northern Ireland): integer → charitycommissionni.org.uk

    Returns an empty string if the charity_number doesn't match the
    expected shape for its register — better than crashing the whole
    run on a single odd row.
    """
    if charity_number is None:
        return ""

    if register_source == "OSCR":
        # OSCR public lookup keyed on SC number
        return (
            f"https://www.oscr.org.uk/about-charities/search-the-register/"
            f"charity-details?number={charity_number}"
        )

    if register_source == "CCNI":
        try:
            n = int(charity_number)
        except (ValueError, TypeError):
            return ""
        return f"https://www.charitycommissionni.org.uk/charity-details/?regid={n}&subid=0"

    # Default: CCEW
    try:
        n = int(charity_number)
    except (ValueError, TypeError):
        return ""
    return (
        "https://register-of-charities.charitycommission.gov.uk"
        f"/charity-search/-/charity-details/{n}"
    )


def run_match(
    limit: int | None = None,
    mode: str = "mock",
    *,
    use_cache: bool = True,
    cache_path: Path = DEFAULT_CACHE_PATH,
    candidate_id: str = "robin",
) -> None:
    candidate = get_candidate(candidate_id)
    shortlist_path = _shortlist_path_for(candidate_id)
    matches_path = _matches_path_for(candidate_id)

    if not shortlist_path.exists():
        print(f"Shortlist not found: {shortlist_path}")
        print(
            "Run `python backend\\app\\matcher\\filter_charities.py` first to "
            "generate the candidate shortlist."
        )
        sys.exit(1)

    df = pd.read_csv(shortlist_path)
    if limit is not None:
        df = df.head(limit)
    total = len(df)

    print("=" * 72)
    print(f"  TRUSTEE MATCHER  -  candidate: {candidate['name']}  -  mode: {mode}")
    print(f"  Charities to process: {total}")
    print(f"  Cache: {'enabled (' + str(cache_path) + ')' if use_cache else 'disabled'}")
    print("=" * 72)

    mark_started(
        candidate_id,
        status="scanning",
        stage_label=f"Scanning {total:,} charities for trustee evidence",
    )

    matches_path.parent.mkdir(parents=True, exist_ok=True)

    n_done = 0
    n_evidence = 0
    n_no_website = 0
    n_scan_failed = 0
    n_cached = 0
    started = time.time()

    cache: Optional[EvalCache] = EvalCache(cache_path) if use_cache else None
    # Cache v2 keys by (candidate, brief, charity, content). Pre-hash
    # the brief once at start of run — the candidate dict doesn't
    # change mid-run, so hashing every row is wasted work. content_hash
    # is per-charity, computed after scan inside _process_one.
    brief_hash = hash_brief(candidate) if cache is not None else ""

    # Cost-tracking snapshot. Used by the per-run cost banner the
    # unadvertised view renders after a Re-run completes. Mirrors
    # the advertised matcher pattern (see match_advertised.py). Only
    # meaningful in live mode — mock runs make no Anthropic calls
    # so there's nothing to log.
    run_started_iso = None
    if mode == "live":
        from cost_tracker import now_iso
        run_started_iso = now_iso()

    try:
        with open(matches_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
            writer.writeheader()

            # Task #126 — parallelise the per-charity scan + Sonnet eval.
            # Same ThreadPoolExecutor pattern as the advertised side (#107),
            # at LOWER concurrency because Playwright is memory-hungry
            # (~150-200 MB per browser instance).
            #
            # Concurrency history:
            #   #126 (initial)  — 4: safe alongside the ~800 MB pandas
            #                       baseline from the legacy filter_charities
            #                       (pre-#96).
            #   #96 follow-up   — 6: pandas baseline gone, peak per-pipeline
            #                       memory now in tens of MB.
            #   #93 follow-up   — 8: CCEW JSON stripped from image (saves
            #                       ~1 GB OS file-cache RAM). 8 × Playwright
            #                       ≈ 1.2-1.6 GB. Total peak alongside
            #                       advertised side\'s 10-way and FastAPI
            #                       base: ~3 GB on the 4 GB VM, ~1 GB
            #                       headroom — comfortable.
            #
            # Anthropic rate ceiling math (Tier 2: 1K RPM / 450K ITPM /
            # 90K OTPM): unadvertised at 8 + advertised at 10 hot
            # simultaneously is ~108 RPM, ~216K ITPM, ~54K OTPM. All
            # well under the ceilings. Memory was always the constraint,
            # not rate limits. Tier 3 upgrade (at $200 lifetime spend)
            # is still on the queue for raising the advertised side
            # specifically — see docs/costs_current.md.
            #
            # GIL behaviour: the Playwright page.wait_for_load_state +
            # the Anthropic HTTP request both release the GIL while
            # waiting on network I/O, so a thread pool gives near-linear
            # parallelism for the I/O-bound work without an async
            # refactor. Cache hits + no_website skips complete instantly
            # and don\'t tie up workers.
            from concurrent.futures import ThreadPoolExecutor, as_completed

            # Tier 3 (19 Jun 2026): bumped 8 → 10. Conservative vs. advertised
            # side (16) because each unadvertised worker also fetches the
            # charity website with httpx + parses HTML for evidence — real
            # memory + bandwidth overhead per worker, not just Anthropic
            # latency. Sonnet OTPM headroom is fine; the cap is workspace
            # memory + website fetch concurrency.
            UNADV_CONCURRENCY = 10

            # Stage 1: pre-build per-row records and freeze the work list.
            # Doing this sequentially is fast — pandas iteration is
            # cheap; what\'s slow is _process_one.
            tasks: list[tuple[int, dict, dict]] = []  # (i, row_dict, record)
            for i, row in df.reset_index(drop=True).iterrows():
                charity_name = row["charity_name"]
                charity_number = row["registered_charity_number"]
                website = row.get("charity_contact_web")
                income = row.get("latest_income")
                register_source = row.get("register_source") or "CCEW"
                record = {
                    "charity_name": charity_name,
                    "registered_charity_number": charity_number,
                    "charity_commission_url": charity_commission_url(
                        charity_number, register_source
                    ),
                    "latest_income": income,
                    "website": website,
                    "mode": mode,
                    "has_evidence": False,
                }
                tasks.append((int(i), row.to_dict(), record))

            def _run_one(
                idx: int, row_dict: dict, record: dict,
            ) -> tuple[int, dict, str, str]:
                """Wrapper around _process_one for the executor. Returns
                (idx, record, tag, msg). Catches exceptions so one
                bad charity can\'t kill the whole pool — the matcher
                continues with a placeholder record for any failure."""
                try:
                    tag, msg = _process_one(
                        row_dict, mode, record,
                        candidate=candidate,
                        candidate_id=candidate_id,
                        brief_hash=brief_hash,
                        cache=cache,
                    )
                    return idx, record, tag, msg or ""
                except Exception as exc:  # noqa: BLE001
                    # Best-effort placeholder — researcher sees a
                    # scan_failed row rather than an aborted run.
                    record["has_evidence"] = False
                    return idx, record, "scan_failed", (
                        f"unexpected error: {type(exc).__name__}: {exc}"
                    )

            # Stage 2: parallel execution. Writes happen serially in the
            # main thread as tasks complete (single file handle, single
            # csv.DictWriter — not thread-safe).
            completed = 0
            last_charity_name = ""
            with ThreadPoolExecutor(max_workers=UNADV_CONCURRENCY) as pool:
                futures = [
                    pool.submit(_run_one, idx, row_dict, record)
                    for idx, row_dict, record in tasks
                ]
                for fut in as_completed(futures):
                    idx, record, tag, msg = fut.result()
                    writer.writerow(record)
                    fh.flush()

                    completed += 1
                    n_done += 1
                    if tag == "evidence":
                        n_evidence += 1
                    elif tag == "no_website":
                        n_no_website += 1
                    elif tag == "scan_failed":
                        n_scan_failed += 1
                    elif tag == "cached":
                        n_cached += 1
                        if record.get("has_evidence"):
                            n_evidence += 1

                    charity_name = record["charity_name"]
                    last_charity_name = charity_name
                    display_name = (
                        charity_name if len(charity_name) <= 48
                        else charity_name[:45] + "..."
                    )
                    print(
                        f"  [{completed:>4}/{total}]  {tag:<11}  "
                        f"{display_name}{(' - ' + msg) if msg else ''}"
                    )

                    # Progress writes throttled to every 5 + final, same
                    # as the original sequential loop. `current_item`
                    # becomes the most recently completed charity name
                    # rather than the strictly-next one — with N
                    # concurrent in flight there\'s no single "current"
                    # any more, but this is still a useful signal.
                    if completed % 5 == 0 or completed == total:
                        mark_progress(
                            candidate_id,
                            current=completed,
                            total=total,
                            current_item=(
                                f"{last_charity_name} "
                                f"({UNADV_CONCURRENCY}-way parallel)"
                            ),  # status label tracks UNADV_CONCURRENCY automatically
                        )

        elapsed = time.time() - started
        print()
        print("=" * 72)
        print(f"  DONE in {elapsed:.0f}s")
        print(f"    Total processed:        {n_done}")
        print(f"    With vacancy evidence:  {n_evidence}")
        print(f"    Cache hits (free):      {n_cached}")
        print(f"    No website on file:     {n_no_website}")
        print(f"    Scan failed (timeout / dead / blocked): {n_scan_failed}")
        no_evidence = n_done - n_evidence - n_no_website - n_scan_failed
        print(f"    No evidence found:      {no_evidence}")
        print("=" * 72)
        if cache is not None:
            print(f"  {cache.stats_summary()}")
        print(f"  Output: {matches_path}")

        # Phase 5b: persist the freshly-written CSV into the DB so
        # the API surfaces fresh matches after every refresh. The
        # CSV stays on disk as the debug artifact (easy to diff
        # between runs); the DB is the source of truth the API
        # reads from. CSV-write happens inside the try block above,
        # so the file is fully closed and flushed by the time we
        # get here.
        try:
            # Imported lazily so this CLI script doesn't pull in the
            # FastAPI/SQLAlchemy stack on `--help` etc.
            from app.db.matches_persistence import persist_match_run_from_csv
            deleted, inserted = persist_match_run_from_csv(
                candidate_id, "unadvertised", matches_path,
            )
            print(
                f"  DB persistence: replaced {deleted} previous "
                f"unadvertised match(es) with {inserted} fresh row(s).",
            )
        except Exception as e:  # noqa: BLE001
            # Don't bail the run on a DB write failure — the CSV is
            # safely on disk. Log loudly so the failure surfaces in
            # uvicorn / Fly logs.
            print(
                f"  WARNING: DB persistence failed: "
                f"{type(e).__name__}: {e}",
            )
            print(
                "  CSV is on disk; API will keep serving previous "
                "DB rows until the next successful run.",
            )

        # Per-run cost summary — only meaningful in live mode (mock
        # makes no Anthropic calls). Writes last_run_cost_* into the
        # status file alongside cache stats so the frontend banner
        # can render "Last run: £X · N calls, M cached" same as
        # advertised. Best-effort: a cost-write failure must not
        # crash an otherwise-good matcher run.
        if run_started_iso is not None:
            try:
                from cost_tracker import summarise_window
                from match_run_status import write_status
                run_summary = summarise_window(
                    run_started_iso, candidate_id=os.environ.get("TM_COST_CANDIDATE") or None,
                )
                cache_hits = cache.hits if cache is not None else 0
                cache_misses = cache.misses if cache is not None else 0
                write_status(
                    candidate_id,
                    last_run_cost_usd=run_summary["usd"],
                    last_run_cost_gbp=run_summary["gbp"],
                    last_run_api_calls=run_summary["calls"],
                    last_run_cache_hits=cache_hits,
                    last_run_cache_misses=cache_misses,
                    last_run_started_at=run_started_iso,
                )
                print(
                    f"  This run: {run_summary['calls']} API calls, "
                    f"${run_summary['usd']:.4f} "
                    f"(~£{run_summary['gbp']:.2f}); "
                    f"{cache_hits} cache hits saved roughly "
                    f"£{cache_hits * 0.010:.2f} more.",
                )
            except Exception as e:  # noqa: BLE001
                print(f"  WARNING: cost summary write failed: {e}")

        mark_completed(candidate_id)
    except Exception as exc:
        # Make sure a crashed match_charities run flips the status to
        # failed so the frontend stops polling forever. Re-raise so the
        # subprocess's exit code is non-zero — the API wrapper sees that.
        mark_failed(candidate_id, f"match_charities crashed: {type(exc).__name__}: {exc}")
        raise
    finally:
        if cache is not None:
            cache.close()


def _process_one(
    row,
    mode: str,
    record: dict,
    *,
    candidate: dict,
    candidate_id: str = "",
    brief_hash: str = "",
    cache: Optional[EvalCache] = None,
) -> tuple[str, str]:
    """Process a single charity row in place into `record`.

    Returns a (tag, short message) pair for progress logging. Tag is one of:
      - "evidence"    — vacancy evidence found (fresh scan + eval)
      - "no_evidence" — pages scanned cleanly, no recruitment language
      - "no_website"  — no URL on file in the Charity Commission register
      - "scan_failed" — site dead / timed out / blocked
      - "cached"      — scan happened, eval came from the cache (no API call)

    **v2 cache flow** (changed May 2026 — see eval_cache.py docstring):

    Cache lookup happens AFTER the website scan, not before. The scan
    is what produces the content text that feeds into the cache key,
    so we have to scan first to know whether to call Sonnet or not.

    The big win: cache hits now correctly invalidate when a charity's
    website changes (new vacancy appears, old one taken down). v1's
    "skip scan on cache hit" was fast on re-runs but blind to website
    changes.

    Trade-off: every run pays scan time even for unchanged sites.
    Scan is free in money terms — just HTTP fetches — so this only
    affects elapsed time, which was already dominated by scans on the
    first run anyway.

    Scan failures are NOT cached so the SSL retry / HTTP fallback gets
    a fresh chance on the next run.
    """
    website = row.get("charity_contact_web")
    if not website or pd.isna(website):
        record["scan_error"] = "no website on file"
        return ("no_website", "")

    charity_number = row["registered_charity_number"]

    # Step 1: scan. Always happens — content_hash needs the actual
    # text to compute, and detecting "this site changed" needs a
    # fresh read every run.
    try:
        scan = scan_charity(str(website))
    except Exception as e:  # noqa: BLE001 — defensive against new error shapes
        record["scan_error"] = f"scan exception: {type(e).__name__}: {e}"
        return ("scan_failed", str(e))

    if not scan.has_any_content:
        record["scan_error"] = scan.homepage.error or "no content"
        return ("scan_failed", scan.homepage.error or "no content")

    # Step 2: hash the scanned content + check cache. A hit means
    # we've evaluated this exact (candidate, brief, charity, content)
    # tuple before and don't need to spend another Sonnet call.
    content_hash = hash_content(scan.combined_text)
    if cache is not None:
        cached = cache.get(
            candidate_id=str(candidate_id),
            brief_hash=brief_hash,
            registered_charity_number=str(charity_number),
            content_hash=content_hash,
        )
        if cached is not None:
            record["has_evidence"] = cached.has_evidence
            record["evidence_quote"] = cached.evidence_quote
            record["evidence_url"] = cached.evidence_url
            record["closing_date"] = cached.closing_date
            record["closing_status"] = classify_closing_status(cached.closing_date)
            record["role_summary"] = cached.role_summary
            record["match_score"] = cached.match_score
            record["match_rationale"] = cached.match_rationale
            record["reason_no_evidence"] = cached.reason_no_evidence
            # Task #169 — propagate vacancy_evidence from cache. Older
            # cache entries pre-date this field and store None; the
            # CSV column stays blank and the frontend renders no chip.
            record["vacancy_evidence"] = (
                getattr(cached, "vacancy_evidence", None) or ""
            )
            if cached.mode:
                record["mode"] = cached.mode
            return ("cached", "")

    # Step 3: cache miss — call Sonnet.
    try:
        result = evaluate_charity(candidate, row["charity_name"], scan, mode=mode)
    except Exception as e:  # noqa: BLE001
        record["scan_error"] = f"eval exception: {type(e).__name__}: {e}"
        return ("scan_failed", str(e))

    record["has_evidence"] = result.has_evidence
    record["evidence_quote"] = result.evidence_quote
    record["evidence_url"] = result.evidence_url
    record["closing_date"] = result.closing_date
    record["closing_status"] = classify_closing_status(result.closing_date)
    record["role_summary"] = result.role_summary
    record["match_score"] = result.match_score
    record["match_rationale"] = result.match_rationale
    record["reason_no_evidence"] = result.reason_no_evidence
    # Task #169 — strength of vacancy evidence Sonnet found.
    # Blank string when Sonnet didn't return the field (mock mode,
    # legacy prompt) so the CSV column exists for every row.
    record["vacancy_evidence"] = getattr(result, "vacancy_evidence", None) or ""
    # Propagate the cascade-stage label from the EvalResult so the
    # researcher reading the CSV can see at a glance which stage
    # produced each row's verdict — e.g. "live (pre-filter)" =
    # Stage 1 free skip, "live (haiku-triage)" = Stage 2 cheap
    # Haiku skip, plain "live" = Stage 3 full Sonnet evaluation.
    record["mode"] = result.mode

    # Persist successful eval to cache. Failed scans are deliberately
    # NOT cached — they get a fresh attempt on every run so transient
    # outages and the SSL retry have a chance to succeed.
    if cache is not None and mode == "live":
        cache.put(
            candidate_id=str(candidate_id),
            brief_hash=brief_hash,
            registered_charity_number=str(charity_number),
            content_hash=content_hash,
            charity_url=str(website),
            result=result,
        )

    return ("evidence" if result.has_evidence else "no_evidence", "")


def reprocess_existing_csv(path: Path = MATCHES_PATH) -> None:
    """Re-classify closing dates on an existing matches CSV without
    re-scanning or re-evaluating anything.

    Used after pulling updated `date_utils` logic to refresh an older
    matches CSV. Reads the file, computes (or recomputes) the
    `closing_status` column for every row, writes the file back in
    place, prints a summary breakdown.

    Idempotent — running it twice on the same file is a no-op on the
    second run (apart from the printed summary).
    """
    if not path.exists():
        print(f"No matches CSV at {path}. Run a full match first.")
        sys.exit(1)

    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)

    if not rows:
        print(f"{path} is empty.")
        return

    # Make sure every row has the column even if the original CSV pre-dates
    # the closing_status field. DictWriter will use OUTPUT_FIELDS which
    # already includes it.
    counts: dict[str, int] = {}
    for row in rows:
        # Only meaningful for evidence-bearing rows, but classify all so
        # the column is consistent across the whole file.
        status = classify_closing_status(row.get("closing_date") or "")
        row["closing_status"] = status
        counts[status] = counts.get(status, 0) + 1

    # Write back. We use OUTPUT_FIELDS to preserve column order; any
    # legacy columns in the source CSV that aren't in OUTPUT_FIELDS
    # would be dropped, so fold them in defensively.
    extra_keys = sorted(set().union(*(set(r.keys()) for r in rows)) - set(OUTPUT_FIELDS))
    fieldnames = list(OUTPUT_FIELDS) + extra_keys

    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)

    n_evidence_rows = sum(1 for r in rows if (r.get("has_evidence") or "").lower() == "true")
    n_evidence_open = sum(
        1
        for r in rows
        if (r.get("has_evidence") or "").lower() == "true"
        and r.get("closing_status") == "open"
    )

    print(f"=== Reprocessed {path} ===")
    print(f"  Total rows:     {len(rows)}")
    for status, n in sorted(counts.items()):
        print(f"  {status:<14} {n:>4}")
    print()
    print(f"  Evidence rows:           {n_evidence_rows}")
    print(f"  Evidence + still open:   {n_evidence_open}")
    print(f"  Evidence + expired/etc:  {n_evidence_rows - n_evidence_open}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Match the candidate shortlist against charity websites for trustee evidence."
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process only the first N charities (recommended for first runs).",
    )
    parser.add_argument(
        "--mode",
        choices=["mock", "live"],
        default="mock",
        help="'mock' uses heuristic evaluation (no API key needed). 'live' calls Claude.",
    )
    parser.add_argument(
        "--reprocess",
        action="store_true",
        help=(
            "Re-classify closing dates on the existing matches CSV without "
            "re-scanning or re-evaluating. Free (no API spend). Use after "
            "updating date_utils logic to refresh an older run's CSV."
        ),
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help=(
            "Disable the per-charity eval cache. Forces every charity "
            "to be re-scanned + re-evaluated from scratch. Useful for "
            "validating the cache itself or for a forced refresh."
        ),
    )
    parser.add_argument(
        "--clear-cache",
        action="store_true",
        help=(
            "Wipe the per-charity eval cache and exit. Use before a full "
            "re-scan when you want to invalidate everything (e.g. after "
            "a prompt change that should cause every eval to be redone)."
        ),
    )
    parser.add_argument(
        "--candidate",
        default="robin",
        choices=list_candidate_ids(),
        help=(
            "Candidate ID to run the matcher for. Reads "
            "outputs/{id}_shortlist_named.csv and writes "
            "outputs/{id}_matches.csv. Default: robin."
        ),
    )
    args = parser.parse_args()

    # Tag every API call in this process with the candidate, for
    # per-researcher cost totals (4 Nov 2026).
    os.environ["TM_COST_CANDIDATE"] = args.candidate or ""
    if args.clear_cache:
        cache = EvalCache(DEFAULT_CACHE_PATH)
        n = cache.clear()
        cache.close()
        print(f"Cleared {n} entries from {DEFAULT_CACHE_PATH}.")
        return

    if args.reprocess:
        reprocess_existing_csv(_matches_path_for(args.candidate))
        return

    run_match(
        limit=args.limit,
        mode=args.mode,
        use_cache=not args.no_cache,
        candidate_id=args.candidate,
    )


if __name__ == "__main__":
    main()
