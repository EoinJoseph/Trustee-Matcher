"""
Matcher → DB persistence (M1.1 phase 5b).

The CSV-based matchers (`backend/app/matcher/match_charities.py` and
`match_advertised.py`) call into this module at the end of a
successful run to push their results into the `matches` table.
That's what makes "Run Matcher" actually update the API: phase 5a
moved the read path to the DB, but until this module existed the
DB stayed frozen at whatever the first backfill ingested.

Concept of operations:

1. Start a `match_runs` row at the top of the run with the
   candidate id and mode (advertised | unadvertised).
2. Run the matcher as before — same CSV output for the debug /
   diff workflow.
3. Once the CSV is on disk, call
   `persist_match_run_from_csv(candidate_id, match_type, csv_path)`
   to:
     - delete every existing Match row for
       (candidate_id, match_type),
     - ingest the fresh CSV's rows tagged with the new run id,
     - mark the run as completed with totals,
     - commit the lot in one transaction so a partial failure
       leaves the previous results in place.
4. The next API request reads the new rows.

The "delete then re-insert tagged" approach (rather than upsert
with `ON CONFLICT`) is deliberate: each matcher run produces a
fresh, complete view of the world. A charity that was matched
last week and is no longer in the new CSV should disappear from
the API, not linger as a stale row.

The matcher scripts run in their own process via subprocess —
they don't share the FastAPI request session — so this module
opens its own SQLAlchemy session via `get_sessionmaker()`. Tests
that need to inject a session (e.g. for the in-memory test DB)
use the session-accepting helpers below directly.
"""

from __future__ import annotations

import csv
import io
import logging
from pathlib import Path
from typing import Optional

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.db import get_sessionmaker
from app.db.matches_backfill import _ingest_csv_rows
from app.db.models import Match, MatchRun

log = logging.getLogger(__name__)


def start_match_run(
    db: Session,
    candidate_id: str,
    mode: str,
) -> MatchRun:
    """Create + flush a new `match_runs` row, return it.

    Caller passes the candidate_id and mode ("advertised" or
    "unadvertised"). The row gets `started_at = now()` automatically;
    `completed_at`, totals, and `error` stay NULL until
    `complete_match_run` is called.

    This is the public entry point for the matcher scripts when they
    want to record run metadata explicitly. The convenience wrapper
    `persist_match_run_from_csv` below uses it under the hood.
    """
    run = MatchRun(candidate_id=candidate_id, mode=mode)
    db.add(run)
    db.flush()  # assign run.id without committing
    return run


def complete_match_run(
    db: Session,
    run: MatchRun,
    *,
    total_charities: Optional[int] = None,
    total_evaluated: Optional[int] = None,
    total_matched: Optional[int] = None,
    api_cost_usd: Optional[float] = None,
    error: Optional[str] = None,
) -> None:
    """Mark a `match_runs` row as finished and store any aggregate
    totals the matcher knows about.

    All counters and `api_cost_usd` are optional — different matchers
    know different things. Just passing `error` (and leaving totals
    None) is the documented way to mark a run that died mid-stream.

    Sets `completed_at = now()` regardless of error state. A run with
    `error IS NOT NULL` is the "we tried, here's why it didn't work"
    breadcrumb future debugging needs.
    """
    from datetime import datetime, timezone
    run.completed_at = datetime.now(timezone.utc)
    if total_charities is not None:
        run.total_charities = total_charities
    if total_evaluated is not None:
        run.total_evaluated = total_evaluated
    if total_matched is not None:
        run.total_matched = total_matched
    if api_cost_usd is not None:
        run.api_cost_usd = api_cost_usd
    if error is not None:
        run.error = error


def _read_csv_rows(csv_path: Path) -> list[dict]:
    """Same NUL-tolerant CSV read as the backfill module — kept inline
    rather than imported from matches_backfill so this module stays
    a self-contained matcher entry point."""
    if not csv_path.exists():
        return []
    with csv_path.open("r", encoding="utf-8", errors="replace") as fh:
        text = fh.read().replace("\x00", "")
    return list(csv.DictReader(io.StringIO(text)))


def replace_matches_for_run(
    db: Session,
    candidate_id: str,
    match_type: str,
    rows: list[dict],
    *,
    match_run_id: int,
) -> tuple[int, int]:
    """Delete every existing Match row for (candidate_id, match_type),
    then insert all `rows` tagged with `match_run_id`.

    Returns `(deleted, inserted)` for caller logging.

    This is the workhorse the matcher scripts call after a successful
    run. Wrapping it in a single DB transaction (handled by the
    caller's session.commit) gives "all or nothing" semantics: a
    partial failure leaves the previous run's results in place.

    Note that `match_feedback` rows currently key on
    `charity_number` strings, NOT on `match_id` — so deleting old
    Match rows here doesn't cascade-delete researcher feedback.
    Phase 5c adds the FK; until then feedback survives matcher
    re-runs as designed.
    """
    # Remember when each role was first seen, so new close matches can
    # be flagged after the replace (app/core/new_matches.py).
    from app.core.new_matches import remember_first_seen, stamp_new_rows

    first_seen = remember_first_seen(db, candidate_id, match_type) if match_type == "advertised" else None
    deleted_result = db.execute(
        delete(Match).where(
            Match.candidate_id == candidate_id,
            Match.match_type == match_type,
        ),
    )
    deleted = deleted_result.rowcount or 0
    db.flush()  # apply the delete before we start re-inserting

    inserted = _ingest_csv_rows(
        db,
        candidate_id,
        match_type,
        rows,
        match_run_id=match_run_id,
    )
    if first_seen is not None:
        new_close = stamp_new_rows(db, candidate_id, match_type, first_seen)
        if new_close:
            log.info("new close matches candidate=%s count=%d", candidate_id, new_close)

    log.info(
        "replace_matches candidate=%s type=%s run_id=%s "
        "deleted=%d inserted=%d",
        candidate_id, match_type, match_run_id, deleted, inserted,
    )
    return deleted, inserted


def persist_match_run_from_csv(
    candidate_id: str,
    match_type: str,
    csv_path: Path,
    *,
    api_cost_usd: Optional[float] = None,
    error: Optional[str] = None,
) -> tuple[int, int]:
    """Top-level convenience wrapper for the matcher scripts.

    Opens its own DB session, creates a MatchRun, replaces the
    candidate's Match rows for the given type with the contents of
    `csv_path`, marks the run complete, commits.

    Returns `(deleted, inserted)`. On any exception the session is
    rolled back so the previous run's results remain intact, and
    the exception is re-raised — the matcher can decide whether to
    surface that to its own caller (the refresh runner) as a non-zero
    exit.
    """
    SessionLocal = get_sessionmaker()
    db = SessionLocal()
    try:
        run = start_match_run(db, candidate_id, match_type)

        rows = _read_csv_rows(csv_path)
        deleted, inserted = replace_matches_for_run(
            db, candidate_id, match_type, rows,
            match_run_id=run.id,
        )

        complete_match_run(
            db, run,
            total_matched=inserted,
            api_cost_usd=api_cost_usd,
            error=error,
        )

        db.commit()
        return deleted, inserted
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
