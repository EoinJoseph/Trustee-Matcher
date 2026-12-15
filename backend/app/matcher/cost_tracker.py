"""
Cost-log reader. Surfaces what we're spending on the Anthropic API
without the researcher needing to open the CSV by hand.

Source of truth is `outputs/api_cost_log.csv` — every Sonnet (and
Haiku) call has a row written by `claude_evaluator._log_api_call`.
This module does no writing; it only aggregates what's already
been logged.

Three things callers need:

1. `summarise_today()` — totals for spend today (UTC). Used by the
   home-page "Today's spend" chip.
2. `summarise_window(since_iso)` — totals starting from a given
   ISO timestamp. Used by match_advertised to compute the
   per-run cost (snapshot start time, then call this when the
   run finishes).
3. `summarise_all()` — calls + spend across the whole log. Used
   by the admin endpoint as a sanity check.

USD ↔ GBP conversion is a fixed constant for now (about 0.79).
A FX-aware version is overkill for our scale; the cost log keeps
the canonical USD figure and the researcher-facing GBP is purely
display.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Anchor the cost log path to the project root, NOT the current
# working directory. Without this, uvicorn launched from `backend/`
# (the standard invocation) resolves the relative "outputs/..." path
# to `backend/outputs/api_cost_log.csv` — which doesn't exist — and
# the cost chip silently reports £0.00 / £0.00 because `_read_rows`
# is tolerant of a missing file. Same shape as the SQLite database
# path in `config.py:_default_database_url`. cost_tracker.py lives
# at `backend/app/matcher/cost_tracker.py`, so 4 parents resolves
# to the project root.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
DEFAULT_COST_LOG = _PROJECT_ROOT / "outputs" / "api_cost_log.csv"

# Display-only FX factor. Source of truth is USD as logged by the
# Anthropic API; this is just for the chip / banner so the researcher
# sees a familiar currency. Update if FX moves materially.
USD_TO_GBP = 0.79


def _parse_row_timestamp(raw: str) -> Optional[datetime]:
    """Parse our ISO timestamp safely. Returns None on garbage so a
    single malformed row doesn't bring down the whole summary.
    """
    if not raw:
        return None
    try:
        # The log writes naive ISO strings (datetime.now().isoformat());
        # treat them as local time but tag UTC for consistent comparisons.
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _read_rows(path: Path = DEFAULT_COST_LOG) -> list[dict]:
    """Yield-as-list of cost log rows, tolerant of a missing file."""
    if not path.exists():
        return []
    try:
        with path.open(encoding="utf-8") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def _summary_from_rows(rows: list[dict]) -> dict:
    """Aggregate a list of rows into the summary shape we return."""
    calls = len(rows)
    usd = 0.0
    by_op: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    for r in rows:
        try:
            cost = float(r.get("cost_usd") or 0.0)
        except ValueError:
            cost = 0.0
        usd += cost

        op = r.get("operation") or "unknown"
        op_bucket = by_op.setdefault(op, {"calls": 0, "usd": 0.0})
        op_bucket["calls"] += 1
        op_bucket["usd"] += cost

        model = r.get("model") or "unknown"
        m_bucket = by_model.setdefault(model, {"calls": 0, "usd": 0.0})
        m_bucket["calls"] += 1
        m_bucket["usd"] += cost

    return {
        "calls": calls,
        "usd": round(usd, 4),
        "gbp": round(usd * USD_TO_GBP, 4),
        "by_operation": {
            op: {"calls": v["calls"], "usd": round(v["usd"], 4)}
            for op, v in by_op.items()
        },
        "by_model": {
            m: {"calls": v["calls"], "usd": round(v["usd"], 4)}
            for m, v in by_model.items()
        },
    }


def _keep(row: dict, candidate_ids: Optional[set]) -> bool:
    """candidate_ids=None means everything (admins). Otherwise only rows
    tagged with one of those candidates (per-user totals, 4 Nov 2026)."""
    return candidate_ids is None or (row.get("candidate_id") or "") in candidate_ids


def summarise_all(path: Path = DEFAULT_COST_LOG, *, candidate_ids: Optional[set] = None) -> dict:
    """Cumulative totals across the entire log."""
    return _summary_from_rows([r for r in _read_rows(path) if _keep(r, candidate_ids)])


def spend_by_candidate(path: Path = DEFAULT_COST_LOG, *, since: Optional[datetime] = None) -> dict[str, float]:
    """USD per candidate_id ('' for untagged rows). For the admin split."""
    out: dict[str, float] = {}
    for r in _read_rows(path):
        if since is not None:
            ts = _parse_row_timestamp(r.get("timestamp") or "")
            if ts is None:
                continue
            if ts.tzinfo is not None:
                ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
            if ts < since:
                continue
        try:
            cost = float(r.get("cost_usd") or 0.0)
        except ValueError:
            cost = 0.0
        key = r.get("candidate_id") or ""
        out[key] = out.get(key, 0.0) + cost
    return out


def summarise_today(
    path: Path = DEFAULT_COST_LOG,
    *,
    now: Optional[datetime] = None,
    candidate_ids: Optional[set] = None,
) -> dict:
    """Totals for today (local-day boundary, midnight to midnight).

    `now` is injectable for deterministic tests.
    """
    wall_now = now or datetime.now()
    day_start = wall_now.replace(hour=0, minute=0, second=0, microsecond=0)

    todays_rows = []
    for r in _read_rows(path):
        if not _keep(r, candidate_ids):
            continue
        ts = _parse_row_timestamp(r.get("timestamp") or "")
        if ts is None:
            continue
        # Strip tz info for comparison if present — the cost log
        # writes naive ISO strings, but be defensive.
        if ts.tzinfo is not None:
            ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
        if ts >= day_start:
            todays_rows.append(r)

    return _summary_from_rows(todays_rows)


def summarise_window(
    since_iso: str,
    *,
    path: Path = DEFAULT_COST_LOG,
    candidate_id: Optional[str] = None,
) -> dict:
    """Totals for log entries whose timestamp is at or after `since_iso`.

    Used by the matcher to compute "this run's cost" — snapshot the
    current ISO time before scoring starts, hand it to this function
    after, get back the spend incurred during the window.
    """
    since = _parse_row_timestamp(since_iso)
    if since is None:
        return _summary_from_rows([])

    if since.tzinfo is not None:
        since = since.astimezone(timezone.utc).replace(tzinfo=None)

    window_rows = []
    for r in _read_rows(path):
        # Per-run cost: only this candidate's calls, so two runs at once
        # don't count each other's spend (4 Nov 2026).
        if candidate_id and (r.get("candidate_id") or "") != candidate_id:
            continue
        ts = _parse_row_timestamp(r.get("timestamp") or "")
        if ts is None:
            continue
        if ts.tzinfo is not None:
            ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
        if ts >= since:
            window_rows.append(r)

    return _summary_from_rows(window_rows)


def now_iso() -> str:
    """Helper for snapshot-this-instant. Same format the cost log uses
    so summarise_window can compare directly."""
    return datetime.now().isoformat(timespec="seconds")


def typical_charity_run_usd(path: Path = DEFAULT_COST_LOG, *, last_n: int = 10) -> Optional[float]:
    """Median cost of recent charity-website runs (11 Nov 2026).

    A "run" is all charity-website calls (operations `evaluate` and
    `triage`) for one candidate on one day. Only rows tagged with a
    candidate count, which means runs from 4 Nov 2026 onwards. Returns
    None until there's at least one. Replaces the hard-coded "roughly
    £15" on the charity websites tab, which Jane Doe noticed was too
    high once Sonnet 5.5 and the score caches came in.
    """
    runs: dict[tuple[str, str], float] = {}
    for r in _read_rows(path):
        if (r.get("operation") or "") not in ("evaluate", "triage"):
            continue
        cid = r.get("candidate_id") or ""
        ts = _parse_row_timestamp(r.get("timestamp") or "")
        if not cid or ts is None:
            continue
        try:
            cost = float(r.get("cost_usd") or 0.0)
        except ValueError:
            continue
        key = (cid, ts.date().isoformat())
        runs[key] = runs.get(key, 0.0) + cost
    if not runs:
        return None
    recent = [v for _, v in sorted(runs.items(), key=lambda kv: kv[0][1])][-last_n:]
    recent.sort()
    mid = len(recent) // 2
    return recent[mid] if len(recent) % 2 else (recent[mid - 1] + recent[mid]) / 2
