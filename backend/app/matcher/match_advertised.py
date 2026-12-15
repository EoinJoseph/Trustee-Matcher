"""
Match advertised trustee roles from every scraped source against
Robin's profile.

This is the unified matcher for the advertised side. It auto-discovers
every CSV in `outputs/` matching `*_trustee_roles.csv` (currently Reach
and NCVO; future sources like Nurole, Charity Job, etc. will be picked
up automatically as they're added) and combines them into a single
pool before filtering and ranking.

For each source role:

- **Hard filter — geography:** the role's listed location must contain
  a Robin-reachable place keyword (his region, his travel cities, or
  a UK-wide signal) OR be fully remote. Hybrid roles in unreachable
  cities are rejected. Unknown / blank locations are kept (researcher
  reviews).
- **Hard filter — closing date:** if a parseable date is in the row
  it must be more than 7 days from today. (TU's "must not close within
  7 days" rule.)
- **Soft scoring (0-10 scale, capped):**
  - Per-candidate cause + focus + skill + geography contributions
    sum to a raw total which is then clamped to a 0-10 range so
    the advertised side renders on the same scale as the
    Sonnet-scored unadvertised side. Without the clamp Robin's
    raw total can reach ~12, which makes "score 8" mean different
    things on different lists.
  - Per-candidate weights live on the candidate dict (see
    `main.py`); examples: primary cause +5, focus area +3, skill
    keyword cap +3, geography proximity +1.

Output: `outputs/robin_advertised_matches.csv` ranked by score, with
each row preserving its source-specific columns (Reach has
`time_commitment`; NCVO has `salary` and `posted_date`; etc).

The deeper bespoke evaluation TU values (e.g. distinguishing "performing
arts charity that supports young people launching a career" vs "any arts
charity") happens at the live-Claude stage when we promote interesting
candidates for closer evaluation. This filter favours false negatives
over false positives so the researcher's review list stays clean.

Run:
    python src\\match_advertised.py
"""

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from date_utils import parse_closing_date as _parse_closing_date
from source_health import is_stale as is_stale_source
from source_health import max_source_age_days

# Make the candidate registry importable when run from project root.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import ROBIN, get_candidate, list_candidate_ids  # noqa: E402

INPUT_DIR = Path("outputs")
INPUT_GLOB = "*_trustee_roles.csv"


def _output_path_for(candidate_id: str) -> Path:
    """Per-candidate output CSV path. Matches the convention seeded
    into the `candidates` table so the API surfaces results without
    any extra wiring."""
    return Path(f"outputs/{candidate_id}_advertised_matches.csv")


CLOSING_DAYS_FLOOR = 7  # roles closing within this many days are excluded

# Single 0-10 scoring scale across both pipelines (advertised keyword
# and unadvertised Claude-semantic). Without this cap the advertised
# raw score can reach ~12 for Robin, which makes "score 8" mean
# different things on different lists. Clamp + the same scale on the
# Claude side gives the researcher one mental model, not two.
MAX_SCORE = 10

# -----------------------------------------------------------
# Compiled per-candidate matcher
# -----------------------------------------------------------
# All keyword patterns now live on the candidate dict (see
# `main.py`). At startup we compile the chosen candidate's regexes
# once into `_CompiledMatcher`; the filter and scoring functions
# accept it as an argument (defaulting to Robin's compiled
# matcher so the existing test suite — which calls these helpers
# without knowing about candidates — still works unchanged).


@dataclass(frozen=True)
class _CompiledMatcher:
    """Pre-compiled regex bundle for one candidate's advertised
    pipeline. Built once per process at startup from the candidate's
    `matcher` config block.
    """

    reachable: re.Pattern
    remote_only: re.Pattern
    near_home: re.Pattern
    travel_cities: re.Pattern

    primary_cause: re.Pattern
    primary_cause_score: int
    primary_cause_label: str

    secondary_cause: re.Pattern
    secondary_cause_score: int
    secondary_cause_label: str

    focus_area: re.Pattern
    focus_area_score: int
    focus_area_label: str

    skill: re.Pattern
    skill_max_bonus: int


def _compile_for(candidate: dict) -> _CompiledMatcher:
    """Compile the candidate's advertised-matcher config into a
    `_CompiledMatcher`. Raises KeyError with a helpful path if a
    required field is missing.
    """
    m = candidate["matcher"]
    flags = re.IGNORECASE
    g = m["geography"]
    s = m["scoring"]
    return _CompiledMatcher(
        reachable=re.compile(g["reachable"], flags),
        remote_only=re.compile(g["remote_only"], flags),
        near_home=re.compile(g["near_home"], flags),
        travel_cities=re.compile(g["travel_cities"], flags),
        primary_cause=re.compile(s["primary_cause"]["pattern"], flags),
        primary_cause_score=s["primary_cause"]["score"],
        primary_cause_label=s["primary_cause"]["label"],
        secondary_cause=re.compile(s["secondary_cause"]["pattern"], flags),
        secondary_cause_score=s["secondary_cause"]["score"],
        secondary_cause_label=s["secondary_cause"]["label"],
        focus_area=re.compile(s["focus_area"]["pattern"], flags),
        focus_area_score=s["focus_area"]["score"],
        focus_area_label=s["focus_area"]["label"],
        skill=re.compile(s["skill_keywords"]["pattern"], flags),
        skill_max_bonus=s["skill_keywords"]["max_bonus"],
    )


# Default = Robin. Tests import the helper functions directly and
# don't pass a candidate; defaulting here keeps their assertions
# intact while letting `main()` flip the matcher via --candidate.
_DEFAULT_MATCHER = _compile_for(ROBIN)


# -----------------------------------------------------------
# Date parsing
# -----------------------------------------------------------

# -----------------------------------------------------------
# Filters and scoring
# -----------------------------------------------------------

# `_parse_closing_date` is imported from `date_utils` at the top of this
# file (aliased to keep the existing call sites + tests stable). It used
# to live here as a private helper, but `src/match_charities.py` needs
# the same logic for closing dates Claude extracts from charity websites
# — so it was lifted to a shared module rather than duplicated.

def _passes_geography(
    location: str,
    matcher: _CompiledMatcher = _DEFAULT_MATCHER,
) -> bool:
    """True if the role's location is somewhere the candidate could
    feasibly serve. Defaults to Robin's matcher for back-compat
    with existing test imports.
    """
    if not location or not location.strip():
        return True  # unknown — keep, researcher will see and decide

    if matcher.reachable.search(location):
        return True

    if matcher.remote_only.search(location):
        return True

    return False


def _is_avoided_title(title: Optional[str], avoid_keywords: list) -> Optional[str]:
    """Return the matched avoid-keyword if the role title contains one,
    or None if the title is fine.

    Used to honour candidate-specific hard exclusions (e.g. Robin
    has explicitly said no Treasurer roles) that aren't a scoring
    question — just a "drop these entirely" filter.
    """
    if not title or not avoid_keywords:
        return None
    title_l = title.lower()
    for kw in avoid_keywords:
        if kw.lower() in title_l:
            return kw
    return None


def _check_closing_date(closing_str: str) -> tuple[bool, str]:
    """Return (passes, human-readable reason)."""
    if not closing_str or not closing_str.strip():
        return True, "no closing date listed"

    parsed = _parse_closing_date(closing_str)
    if parsed is None:
        return True, f"unparseable closing date '{closing_str}' — kept"

    days_left = (parsed - datetime.now()).days
    if days_left <= CLOSING_DAYS_FLOOR:
        return False, f"closes in {days_left} days (< {CLOSING_DAYS_FLOOR + 1}) — excluded"
    return True, f"closes in {days_left} days"


def _score_role(
    row: dict,
    matcher: _CompiledMatcher = _DEFAULT_MATCHER,
) -> tuple[int, list[str]]:
    """Score a role for fit with the candidate. Returns (total_score, reasons).

    `matcher` defaults to Robin's compiled regex bundle so the
    existing test suite (which calls this without a candidate
    argument) keeps the same behaviour.
    """
    title = row.get("role_title") or ""
    charity = row.get("charity_name") or ""
    description = row.get("description") or ""
    location = row.get("location") or ""
    haystack = f"{title} {charity} {description}"

    score = 0
    reasons: list[str] = []

    if matcher.primary_cause.search(haystack):
        score += matcher.primary_cause_score
        reasons.append(
            f"{matcher.primary_cause_label} (+{matcher.primary_cause_score})"
        )
    elif matcher.secondary_cause.search(haystack):
        score += matcher.secondary_cause_score
        reasons.append(
            f"{matcher.secondary_cause_label} (+{matcher.secondary_cause_score})"
        )

    if matcher.focus_area.search(haystack):
        score += matcher.focus_area_score
        reasons.append(
            f"{matcher.focus_area_label} (+{matcher.focus_area_score})"
        )

    skill_hits = set(m.group(0).lower() for m in matcher.skill.finditer(haystack))
    if skill_hits:
        bonus = min(matcher.skill_max_bonus, len(skill_hits))
        score += bonus
        reasons.append(f"skill keywords {sorted(skill_hits)} (+{bonus})")

    if matcher.near_home.search(location):
        score += 1
        reasons.append("geography near home (+1)")
    elif matcher.travel_cities.search(location):
        score += 1
        reasons.append("travel city (+1)")

    # Clamp to the shared 0-10 scale. Raw totals can exceed 10 for
    # candidates whose cause/focus/skill/geo weights stack — without
    # the clamp the advertised side renders on a different scale to
    # the Sonnet-scored unadvertised side and "score 8" means
    # different things in different lists.
    return min(score, MAX_SCORE), reasons


# -----------------------------------------------------------
# Source loading
# -----------------------------------------------------------

def _discover_sources() -> list[Path]:
    """Find all source CSVs to combine. Excludes any matcher output
    files (advertised/unadvertised) that happen to match the glob.
    The current INPUT_GLOB doesn't actually overlap with the output
    naming convention, but keeping the explicit exclusion is cheap
    insurance against a future rename creating a feedback loop.
    """
    sources = sorted(INPUT_DIR.glob(INPUT_GLOB))
    sources = [
        p for p in sources
        if not p.name.endswith("_advertised_matches.csv")
        and not p.name.endswith("_matches.csv")
    ]
    # Skip source CSVs that haven't been rewritten recently. A scraper
    # keeps its last CSV when a fetch fails, so a source that broke for
    # good (Women on Boards → Nurole paywall, found 3 Nov 2026) would
    # otherwise keep feeding months-old roles into every match.
    fresh = []
    for p in sources:
        if is_stale_source(p):
            print(f"  - {p.name:<35} SKIPPED (older than "
                  f"{max_source_age_days()} days; source not refreshing)")
            continue
        fresh.append(p)
    return fresh


def _load_combined() -> tuple[list[dict], list[str]]:
    """Read every source CSV and combine.

    Returns:
        (rows, columns) — rows is a flat list of dicts; columns is the
        ordered union of every column seen across all source CSVs (so
        Reach's `time_commitment`, NCVO's `posted_date` and `salary`
        all survive into the combined output).
    """
    sources = _discover_sources()
    if not sources:
        raise FileNotFoundError(
            f"No source files found matching {INPUT_DIR}/{INPUT_GLOB}. "
            "Run a scraper first (e.g. `python src/reach_scraper.py`)."
        )

    print(f"Found {len(sources)} source file(s):")
    all_rows: list[dict] = []
    all_columns: list[str] = []
    seen_columns: set[str] = set()

    for path in sources:
        # Defensive NUL strip — some scraper outputs occasionally
        # contain stray U+0000 bytes (most commonly when the source
        # response was misencoded mid-scrape). Python's csv module
        # rejects rows with NULs entirely, so without this every
        # subsequent matcher run on the affected source CSV bails.
        # Strip on read; the cost is one in-memory copy per source
        # file (the largest is ~150 KB) which is nothing.
        with open(path, encoding="utf-8") as fh:
            sanitised = (line.replace("\x00", "") for line in fh)
            reader = csv.DictReader(sanitised)
            for col in reader.fieldnames or []:
                if col not in seen_columns:
                    seen_columns.add(col)
                    all_columns.append(col)
            rows = list(reader)

        # Ensure every row has a `source` set. CSVs that already have one
        # keep it; CSVs that don't get a source derived from the filename
        # (e.g. `reach_trustee_roles.csv` → "reach").
        derived_source = path.stem.replace("_trustee_roles", "")
        for row in rows:
            if not row.get("source"):
                row["source"] = derived_source

        print(f"  - {path.name:<35} {len(rows):>5} roles")
        all_rows.extend(rows)

    return all_rows, all_columns


# -----------------------------------------------------------
# Main pipeline
# -----------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Match advertised trustee roles for a candidate.",
    )
    parser.add_argument(
        "--candidate",
        default="robin",
        choices=list_candidate_ids(),
        help="Candidate ID to run the matcher for (default: robin).",
    )
    parser.add_argument(
        "--scoring-mode",
        default="keyword",
        choices=["keyword", "semantic", "both"],
        help=(
            "Scoring path: 'keyword' (default — regex on role text, "
            "fast, free, no API). 'semantic' (Sonnet on each role, "
            "spends ~£0.01/role, sharper). 'both' (run both, write "
            "both scores to the CSV — used for validation diffs)."
        ),
    )
    parser.add_argument(
        "--evaluator-mode",
        default="mock",
        choices=["mock", "live"],
        help=(
            "When --scoring-mode is semantic or both: 'mock' (default — "
            "deterministic stub, no API spend, useful for plumbing "
            "tests) or 'live' (real Sonnet call, billed)."
        ),
    )
    args = parser.parse_args()

    # Keep the per-candidate status file's updated_at fresh from the
    # moment match_advertised starts. Without these intermediate writes,
    # the gap between wrapper's mark_started and the first scoring-loop
    # mark_progress (which only fires after load + hard filter — can be
    # 1-3 min on slow Fly CPU) can let the API's 8-min staleness check
    # falsely flag the run as "interrupted". Researcher then sees the
    # amber "Last run was interrupted" banner even though scoring is
    # actively progressing in the background. Seen on production launch
    # day (15 May 2026) — Eoin reported "0% Starting..." then "Last run
    # interrupted" cycles while the matcher was actually working fine.
    try:
        from advertised_run_status import write_status as _write_status
        _write_status(
            args.candidate,
            status="matching",
            stage_label="Loading candidate brief and matcher rules…",
        )
    except Exception:
        pass

    # Tag every API call in this process with the candidate, for
    # per-researcher cost totals (4 Nov 2026).
    os.environ["TM_COST_CANDIDATE"] = args.candidate or ""
    candidate = get_candidate(args.candidate)
    matcher = _compile_for(candidate)
    output_path = _output_path_for(args.candidate)

    # Lazy imports — the semantic path pulls in the Anthropic SDK
    # via advertised_evaluator.py. Keeping that out of the keyword-only
    # path means `--help` and `--scoring-mode keyword` runs don't pay
    # the import cost or fail if the SDK isn't installed.
    if args.scoring_mode in ("semantic", "both"):
        from advertised_eval_cache import (  # noqa: F401
            AdvertisedEvalCache,
            hash_brief,
            hash_role_content,
        )
        from advertised_evaluator import evaluate_role  # noqa: F401

    print("=" * 72)
    print(f"  MATCH ADVERTISED ROLES → {candidate['name'].upper()}")
    print(f"  Scoring mode: {args.scoring_mode}", end="")
    if args.scoring_mode in ("semantic", "both"):
        print(f"  (evaluator: {args.evaluator_mode})")
    else:
        print()
    print("=" * 72)

    try:
        from advertised_run_status import write_status as _write_status
        _write_status(
            args.candidate,
            stage_label="Loading scraped role CSVs…",
        )
    except Exception:
        pass

    try:
        rows, columns = _load_combined()
    except FileNotFoundError as e:
        print(str(e))
        return

    print(f"  Combined total: {len(rows)} roles across all sources")
    print()

    try:
        from advertised_run_status import write_status as _write_status
        _write_status(
            args.candidate,
            stage_label=f"Applying hard filters to {len(rows):,} roles…",
        )
    except Exception:
        pass

    avoid_keywords = candidate.get("avoid_role_titles") or []
    if avoid_keywords:
        print(f"  Candidate-specific avoid list: {avoid_keywords}")
        print()

    # Open the semantic cache once if we'll need it. None signals
    # "keyword-only path" to the inner loop.
    semantic_cache = None
    brief_hash = None
    if args.scoring_mode in ("semantic", "both"):
        semantic_cache = AdvertisedEvalCache()
        brief_hash = hash_brief(candidate)

    # Cost-tracking snapshot. Used by the per-run cost banner the
    # frontend renders after a refresh — researchers (and TU finance)
    # need to see what each click cost. We write the cost summary
    # into the status file at the end of the run; the frontend reads
    # `last_run_cost_*` fields off the matches API response.
    run_started_iso = None
    if args.scoring_mode in ("semantic", "both") and args.evaluator_mode == "live":
        from cost_tracker import now_iso
        run_started_iso = now_iso()

    rejected_geo: list[dict] = []
    rejected_close: list[tuple[dict, str]] = []
    rejected_avoided: list[tuple[dict, str]] = []
    matches: list[dict] = []

    # ---- Pass 1: hard filters ----
    # Resolve everything that can be decided without scoring first,
    # so the scoring loop knows the true total up-front and the
    # progress bar's "X of Y" matches what's actually being processed.
    eligible: list[tuple[dict, str]] = []  # (row, close_reason)
    for row in rows:
        avoided = _is_avoided_title(row.get("role_title") or "", avoid_keywords)
        if avoided:
            rejected_avoided.append((row, avoided))
            continue

        if not _passes_geography(row.get("location") or "", matcher):
            rejected_geo.append(row)
            continue

        passes_close, close_reason = _check_closing_date(row.get("closing_date") or "")
        if not passes_close:
            rejected_close.append((row, close_reason))
            continue

        eligible.append((row, close_reason))

    # ---- Pass 1b: second chance for geography rejections ----
    # The keyword filter misses boroughs, districts and postcodes, and
    # its rejections were silent. In live semantic runs the fast model
    # takes one cheap, cached look and lets through anything the
    # candidate could plausibly attend (3 Nov 2026). The scorer's
    # geography cap then keeps the score honest.
    if (
        rejected_geo
        and args.scoring_mode in ("semantic", "both")
        and args.evaluator_mode == "live"
    ):
        from geo_second_chance import rescue as _geo_rescue

        rescued, rejected_geo = _geo_rescue(candidate, rejected_geo)
        for row in rescued:
            passes_close, close_reason = _check_closing_date(row.get("closing_date") or "")
            if not passes_close:
                rejected_close.append((row, close_reason))
                continue
            eligible.append((row, close_reason))
        print(f"Geography second chance: {len(rescued)} rescued, {len(rejected_geo)} still rejected")

    # ---- Pass 1c: read the full advert (11 Nov 2026) ----
    # Most scrapers only keep the listing-card teaser, and CharityJob
    # keeps no description at all, so the scorer missed skills adverts
    # state plainly (Jane Doe: Coach Core asks for HR, matcher said "no
    # description"). Open each short-description role's own page, plus
    # any role pack it links to, before scoring. Cached per URL for 14
    # days; plain web fetching, no API cost.
    if (
        eligible
        and args.scoring_mode in ("semantic", "both")
        and args.evaluator_mode == "live"
        and os.environ.get("TM_READ_FULL_ADVERTS", "1") != "0"
    ):
        try:
            from advert_reader import enrich as _read_full_adverts

            adv_stats = _read_full_adverts([row for row, _ in eligible])
            print(
                "Full adverts: {needed} needed, {from_cache} from cache, {fetched} fetched, "
                "{failed} unreadable, {closing_found} closing dates found".format(**adv_stats)
            )
            # A closing date found inside the advert or role pack can
            # mean the role has already closed.
            still: list[tuple[dict, str]] = []
            for row, close_reason in eligible:
                passes_close, new_reason = _check_closing_date(row.get("closing_date") or "")
                if not passes_close:
                    rejected_close.append((row, new_reason))
                    continue
                still.append((row, new_reason or close_reason))
            eligible = still
        except Exception as exc:  # noqa: BLE001 — never block scoring
            print(f"Full adverts: skipped ({type(exc).__name__}: {exc})")

    # ---- Pass 2: scoring ----
    # Per-role progress for the per-candidate status file. Only fires
    # in semantic mode — keyword scoring is microsecond-fast and
    # progress updates would just add noise. The progress total is
    # the eligible-roles count (after hard filters) so the bar maps
    # cleanly to "scoring role X of Y" rather than to some abstract
    # internal step counter (the source of the "stuck at 10/10"
    # bug Eoin caught on the first live run).
    semantic_progress = (
        args.scoring_mode in ("semantic", "both")
        and args.evaluator_mode == "live"
    )
    eligible_total = len(eligible)
    if semantic_progress and eligible_total:
        try:
            from advertised_run_status import mark_progress
            mark_progress(
                args.candidate,
                current=0,
                total=eligible_total,
                stage_label=f"Scoring 0 of {eligible_total} roles (Sonnet)",
            )
            # When invoked by the global refresh-all wrapper, mirror
            # the stage_label to the global status file too. Without
            # this the wrapper's subprocess.run blocks for 2-10 min
            # per candidate without writing to global, the global
            # file's updated_at goes stale (>8 min), the API runtime-
            # promotes it to "stale", and the frontend hides the
            # banner mid-refresh. Wrapper sets TM_GLOBAL_REFRESH=1
            # in env when calling us. See BUILD_LOG 2026-05-13 for
            # the diagnosis.
            if os.environ.get("TM_GLOBAL_REFRESH") == "1":
                from advertised_run_status import write_global_status
                write_global_status(
                    stage_label=(
                        f"Scoring 0 of {eligible_total} roles for "
                        f"{args.candidate}"
                    ),
                )
        except Exception:
            # Status writes are best-effort — if the file isn't
            # writable (CLI run without the wrapper, perms issue, etc.)
            # the matcher itself must keep going regardless.
            pass

    # Task #107 — parallelise the live Sonnet calls via a thread pool.
    # Three stages:
    #   1. Sequential fast pass: keyword score, cache check, partial
    #      `out` dict assembly. Identify which rows need a live eval.
    #   2. Parallel pass: ThreadPoolExecutor of N workers, each running
    #      evaluate_role on one row. As-completed iteration drives
    #      progress updates + cache writes.
    #   3. Sequential merge pass: stitch live-eval results into the
    #      partial out dicts in original order so ranking is deterministic.
    #
    # GIL behaviour: the Anthropic HTTP request releases the GIL while
    # waiting for Anthropic's servers (which is ~99% of the per-call
    # time), so a thread pool gives near-linear parallelism for I/O-
    # bound work without the async refactor cost.
    #
    # Tier 3 (lifetime spend >$200, crossed 19 Jun 2026): Sonnet's OTPM
    # ceiling is 400K. At average ~600 output tokens per role evaluation,
    # 16 concurrent workers peak at ~10K tokens in flight — comfortably
    # under the limit with headroom for prompt-cache writes. Bumped from
    # 10 → 16 per the deferred Sprint-2 plan in BUILD_LOG (19-20 May).
    SCORING_CONCURRENCY = 16

    # Stage 1: fast pass — keyword scoring + cache check
    prepared: list[dict] = []  # one row per eligible role, in order
    cache_misses: list[tuple[int, dict, str]] = []  # (idx, row, content_hash)

    for i, (row, close_reason) in enumerate(eligible, start=1):
        keyword_score, keyword_reasons = _score_role(row, matcher)
        out = dict(row)

        item = {
            "idx": i,
            "row": row,
            "close_reason": close_reason,
            "out": out,
            "keyword_score": keyword_score,
            "keyword_reasons": keyword_reasons,
            "needs_live": False,
            "cached_result": None,
            "content_hash": None,
        }

        if args.scoring_mode == "keyword":
            out["match_score"] = keyword_score
            out["match_reasons"] = (
                "; ".join(keyword_reasons)
                if keyword_reasons
                else "no cause/skill keyword match"
            )
        else:
            role_content_hash = hash_role_content(row)
            item["content_hash"] = role_content_hash
            cached = semantic_cache.get(
                candidate_id=args.candidate,
                brief_hash=brief_hash,
                role_url=row.get("role_url") or "",
                role_content_hash=role_content_hash,
            )
            cached_is_usable = (
                cached is not None
                and (
                    args.evaluator_mode != "live"
                    or cached.mode == "live"
                )
            )
            if cached_is_usable:
                item["cached_result"] = cached
            else:
                item["needs_live"] = True
                cache_misses.append((i, row, role_content_hash))

        prepared.append(item)

    # Stage 2: parallel evaluator for cache misses
    eval_results_by_idx: dict[int, "AdvertisedEvalResult"] = {}

    if cache_misses and args.scoring_mode in ("semantic", "both"):
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from advertised_evaluator import AdvertisedEvalResult

        def _eval_one(
            idx: int, row_dict: dict,
        ) -> tuple[int, "AdvertisedEvalResult", Exception | None]:
            try:
                result = evaluate_role(
                    candidate, row_dict, mode=args.evaluator_mode,
                )
                return idx, result, None
            except Exception as exc:  # noqa: BLE001
                return idx, None, exc  # type: ignore[return-value]

        with ThreadPoolExecutor(max_workers=SCORING_CONCURRENCY) as pool:
            futures = [
                pool.submit(_eval_one, idx, row_dict)
                for idx, row_dict, _ in cache_misses
            ]
            completed = 0
            for fut in as_completed(futures):
                completed += 1
                idx, result, exc = fut.result()

                if exc is not None:
                    print(
                        f"WARNING: role eval failed at index {idx}: "
                        f"{type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
                    item = prepared[idx - 1]
                    result = AdvertisedEvalResult(
                        role_url=item["row"].get("role_url") or "",
                        match_score=0,
                        match_rationale=(
                            f"(Evaluation failed: {type(exc).__name__}. "
                            f"Re-run to retry.)"
                        ),
                        mode=args.evaluator_mode,
                    )
                else:
                    # Cache write — only persist live results
                    if result.mode == "live":
                        item = prepared[idx - 1]
                        semantic_cache.put(
                            candidate_id=args.candidate,
                            brief_hash=brief_hash,
                            role_url=item["row"].get("role_url") or "",
                            role_content_hash=item["content_hash"],
                            result=result,
                        )

                eval_results_by_idx[idx] = result

                # Progress every 5 completions + at the end. Use the
                # global eligible_total so the bar maps to the full
                # role count, not just cache misses (a re-run with
                # most hits cached would otherwise jump to 100% on
                # the first uncached call).
                if semantic_progress and (
                    completed % 5 == 0 or completed == len(cache_misses)
                ):
                    try:
                        from advertised_run_status import mark_progress
                        # Approximate "current" as: cache hits + completed
                        # cache-miss evals. Roughly reflects work done.
                        cache_hit_count = (
                            len(prepared)
                            - len(cache_misses)
                            - sum(
                                1 for it in prepared
                                if it["needs_live"] and it["idx"] not in eval_results_by_idx
                            )
                            + completed  # already counted
                        )
                        # Simpler/safer: just count completed cache misses
                        # plus the always-known cache hits.
                        cache_hit_count = (
                            len(prepared) - len(cache_misses) + completed
                        )
                        mark_progress(
                            args.candidate,
                            current=cache_hit_count,
                            total=eligible_total,
                            stage_label=(
                                f"Scoring {cache_hit_count} of {eligible_total} "
                                f"roles (Sonnet, {SCORING_CONCURRENCY}-way parallel)"
                            ),
                        )
                        if os.environ.get("TM_GLOBAL_REFRESH") == "1":
                            from advertised_run_status import write_global_status
                            write_global_status(
                                stage_label=(
                                    f"Scoring {cache_hit_count} of {eligible_total} "
                                    f"roles for {args.candidate}"
                                ),
                            )
                    except Exception:
                        pass

    # Stage 3: merge — assemble matches list in original order
    for item in prepared:
        out = item["out"]
        keyword_score = item["keyword_score"]
        keyword_reasons = item["keyword_reasons"]

        if args.scoring_mode != "keyword":
            # Pick the eval_result: cached, fresh, or placeholder if neither.
            if item["cached_result"] is not None:
                eval_result = item["cached_result"]
            elif item["needs_live"] and item["idx"] in eval_results_by_idx:
                eval_result = eval_results_by_idx[item["idx"]]
            else:
                # Shouldn't happen but defensive — keep semantic columns
                # populated with a deterministic placeholder.
                from advertised_evaluator import AdvertisedEvalResult
                eval_result = AdvertisedEvalResult(
                    role_url=item["row"].get("role_url") or "",
                    match_score=0,
                    match_rationale="(no result)",
                    mode=args.evaluator_mode,
                )

            out["match_score"] = (
                eval_result.match_score
                if eval_result.match_score is not None
                else 0
            )
            out["match_reasons"] = (
                eval_result.match_rationale or "(no rationale)"
            )
            out["semantic_facets_json"] = json.dumps(eval_result.facets)
            out["semantic_red_flags_json"] = json.dumps(eval_result.red_flags)

            if args.scoring_mode == "both":
                out["keyword_score"] = keyword_score
                out["keyword_reasons"] = (
                    "; ".join(keyword_reasons) if keyword_reasons else ""
                )

        out["closing_check"] = item["close_reason"]
        matches.append(out)

    # Rank: highest score first; within same score, soonest-closing first.
    def _sort_key(r: dict) -> tuple:
        score = -int(r.get("match_score") or 0)
        parsed = _parse_closing_date(r.get("closing_date") or "")
        date_part = parsed if parsed else datetime.max
        return (score, date_part)

    matches.sort(key=_sort_key)

    # Write the unified output, preserving every source's columns plus
    # the match-decision columns. The semantic-mode columns
    # (facets_json, red_flags_json, plus keyword_score/keyword_reasons
    # in 'both' mode) only appear when those fields are populated.
    extra_fields = ["match_score", "match_reasons", "closing_check"]
    if args.scoring_mode in ("semantic", "both"):
        extra_fields.extend(["semantic_facets_json", "semantic_red_flags_json"])
    if args.scoring_mode == "both":
        extra_fields.extend(["keyword_score", "keyword_reasons"])
    out_columns = columns + [f for f in extra_fields if f not in columns]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=out_columns, extrasaction="ignore")
        writer.writeheader()
        for r in matches:
            writer.writerow(r)

    # Phase 5b: persist to the DB alongside the CSV so the API
    # surfaces fresh matches after every refresh. The CSV remains
    # the debug artifact (easy to diff between runs); the DB is
    # the source of truth the API reads from.
    try:
        # Imported lazily so this CLI script doesn't pull in the
        # FastAPI/SQLAlchemy stack on `--help` or pre-empt env-var
        # checks the DB session would do at import time.
        from app.db.matches_persistence import persist_match_run_from_csv
        deleted, inserted = persist_match_run_from_csv(
            args.candidate, "advertised", output_path,
        )
        print(
            f"DB persistence: replaced {deleted} previous "
            f"advertised match(es) with {inserted} fresh row(s).",
        )
    except Exception as e:  # noqa: BLE001
        # Don't bail the whole run on a DB write failure — the CSV
        # is on disk, the next request will lazy-backfill it via
        # the API path. Log loudly so the failure is visible in
        # uvicorn logs / Fly tail.
        print(f"WARNING: DB persistence failed: {type(e).__name__}: {e}")
        print("CSV is still on disk; API will lazy-backfill on next read.")

    # ---- Summary ----
    if rejected_avoided:
        print(f"Rejected (candidate avoid-list):     {len(rejected_avoided)}")
    print(f"Rejected (geography unreachable):    {len(rejected_geo)}")
    print(f"Rejected (closes in <={CLOSING_DAYS_FLOOR} days):    {len(rejected_close)}")
    print(f"Matches written:                     {len(matches)}")
    print()

    # Per-source breakdown of the surviving matches.
    if matches:
        source_counts = Counter(m.get("source", "unknown") for m in matches)
        print("Matches by source:")
        for src, n in sorted(source_counts.items(), key=lambda x: -x[1]):
            print(f"  {src:>10}:  {n:>4}")
        print()

    if rejected_avoided:
        print(f"Sample avoid-list rejections (showing up to 5 of {len(rejected_avoided)}):")
        for r, kw in rejected_avoided[:5]:
            print(f"  - [{r.get('source','?')}] {(r.get('role_title') or '')[:46]}  | matched avoid keyword: {kw!r}")
        print()

    if rejected_geo:
        print(f"Sample geography rejections (showing up to 5 of {len(rejected_geo)}):")
        for r in rejected_geo[:5]:
            print(f"  - [{r.get('source','?')}] {(r.get('role_title') or '')[:46]}  | location: {r.get('location') or 'n/a'}")
        print()

    if rejected_close:
        print(f"Sample closing-soon rejections (showing up to 5 of {len(rejected_close)}):")
        for r, reason in rejected_close[:5]:
            print(f"  - [{r.get('source','?')}] {(r.get('role_title') or '')[:46]}  | {reason}")
        print()

    # Score distribution
    if matches:
        score_dist: dict[int, int] = {}
        for r in matches:
            s = int(r["match_score"])
            score_dist[s] = score_dist.get(s, 0) + 1
        print("Score distribution (higher = better fit):")
        for s in sorted(score_dist.keys(), reverse=True):
            bar = "#" * min(40, score_dist[s])
            print(f"  {s:>2} pts:  {score_dist[s]:>4}  {bar}")
        print()

    # Cache stats — only meaningful when semantic scoring ran.
    # Hit rate of 100% on a re-run = caching is working as designed.
    if semantic_cache is not None:
        print(semantic_cache.stats_summary())
        # Per-run cost — only meaningful when LIVE Sonnet was running.
        # Writes go to the per-candidate status file alongside cache
        # stats so the matches view can render a "this refresh cost
        # £X" banner next to the score-distribution histogram.
        if run_started_iso is not None:
            try:
                from advertised_run_status import write_status
                from cost_tracker import summarise_window
                run_summary = summarise_window(
                    run_started_iso, candidate_id=os.environ.get("TM_COST_CANDIDATE") or None,
                )
                write_status(
                    args.candidate,
                    last_run_cost_usd=run_summary["usd"],
                    last_run_cost_gbp=run_summary["gbp"],
                    last_run_api_calls=run_summary["calls"],
                    last_run_cache_hits=semantic_cache.hits,
                    last_run_cache_misses=semantic_cache.misses,
                    last_run_started_at=run_started_iso,
                )
                print(
                    f"This run: {run_summary['calls']} API calls, "
                    f"${run_summary['usd']:.4f} (~£{run_summary['gbp']:.2f}); "
                    f"cache hits saved roughly "
                    f"£{semantic_cache.hits * 0.011:.2f} more.",
                )
            except Exception as e:  # noqa: BLE001
                # Cost reporting is best-effort — never let it crash
                # an otherwise-good run.
                print(f"WARNING: cost summary write failed: {e}")
        semantic_cache.close()
        print()

    print(f"Output: {output_path}")
    print()
    print("Top 10 matches:")
    print("-" * 72)
    for r in matches[:10]:
        loc = r.get("location") or "location n/s"
        time_or_pay = r.get("time_commitment") or r.get("salary") or "time/pay n/s"
        print(f"  [{r['match_score']:>2}] [{r.get('source','?'):>5}] {r['role_title']}")
        print(f"        Charity: {r['charity_name']}")
        print(f"        {loc} | {time_or_pay} | closes: {r.get('closing_date') or 'n/s'}")
        print(f"        Why: {r['match_reasons']}")
        print()


if __name__ == "__main__":
    main()
