"""
CSV → DB backfill for the `matches` table.

Until M1.1 phase 5, the matcher pipeline wrote per-candidate CSVs to
`outputs/` and the API read them back at request time. Phase 5 puts
those rows into the `matches` table. The matcher's writer side hasn't
been migrated yet — that's a separate commit — so we still have a
collection of historical CSVs sitting on disk that we'd lose access
to if we just flipped the API over to DB-only reads.

This module bridges the gap. On the API side, when a request lands
for a candidate's matches and the table has zero rows for that
(candidate_id, match_type), we ingest the candidate's CSV into rows
on demand. The unique constraint
`(candidate_id, match_type, match_key)` makes the ingest idempotent
— re-running it on the same data does nothing.

Two ingest entry points are exposed:

- `backfill_candidate_csv_if_needed(db, candidate, match_type)`:
  the on-demand path called from the matches endpoint. Returns the
  count of rows ingested (0 if rows already exist or the CSV is
  missing).
- `backfill_all(db)`: a sweep across every candidate's CSVs,
  intended for one-shot use either from a script or from the
  application lifespan hook on first run after deploy.

Both build on `_ingest_csv_rows`, which is the actual workhorse:
read a CSV, build `Match` ORM rows, upsert.
"""

from __future__ import annotations

import csv
import io
import logging
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Candidate, Match

log = logging.getLogger(__name__)

# Project root resolution — matches_backfill.py lives at
# backend/app/db/matches_backfill.py so four parents up is the
# project root. Same convention the matches API uses.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def _resolve_csv_path(csv_path_str: str) -> Path:
    """Resolve a candidate's CSV path against the project root.

    Stored relative in the DB so rows are portable; turned absolute
    here so callers don't need to know about project layout.
    """
    p = Path(csv_path_str)
    if not p.is_absolute():
        p = _PROJECT_ROOT / p
    return p


def _read_csv_rows(csv_path: Path) -> list[dict]:
    """Read a matches CSV from disk, returning row dicts.

    Defensively strips NUL bytes that occasionally creep into the
    advertised pipeline's `description` field (same trick the API
    endpoint uses).
    """
    if not csv_path.exists():
        return []
    with csv_path.open("r", encoding="utf-8", errors="replace") as fh:
        text = fh.read().replace("\x00", "")
    return list(csv.DictReader(io.StringIO(text)))


def _coerce_int(value: Optional[str]) -> Optional[int]:
    """CSV cells are strings; convert score-like fields to int when
    they look numeric, return None for blanks / non-numeric / errors.
    """
    if value is None:
        return None
    s = value.strip()
    if not s:
        return None
    try:
        return int(float(s))  # tolerate "8.0" etc.
    except (ValueError, TypeError):
        return None


def _coerce_bool(value: Optional[str]) -> Optional[bool]:
    """has_evidence is written as "True" / "False" / "" by the
    unadvertised pipeline. Anything else returns None (we'd rather
    surface NULL than guess wrong).
    """
    if value is None:
        return None
    s = value.strip().lower()
    if s in {"true", "yes", "1", "t", "y"}:
        return True
    if s in {"false", "no", "0", "f", "n"}:
        return False
    return None


def _row_identity(row: dict, match_type: str) -> Optional[str]:
    """Pick the natural identity field for the row.

    Unadvertised: `registered_charity_number` — short stable string
    from CCEW / OSCR / CCNI registers.
    Advertised:   `role_url` — the URL of the role on the source job
                  board, the only stable per-row identifier in that
                  schema.

    Returns None if the row has no identity field — that row gets
    skipped on ingest rather than getting a synthetic key (we'd
    rather lose a row than introduce a duplicate-prone key).
    """
    if match_type == "unadvertised":
        return (row.get("registered_charity_number") or "").strip() or None
    if match_type == "advertised":
        return (row.get("role_url") or "").strip() or None
    return None


def _ingest_csv_rows(
    db: Session,
    candidate_id: str,
    match_type: str,
    rows: list[dict],
    *,
    match_run_id: Optional[int] = None,
) -> int:
    """Ingest a list of CSV row-dicts into the matches table.

    Idempotent: skips rows whose (candidate_id, match_type, match_key)
    already exists. Returns the count of newly inserted rows (NOT
    including skipped duplicates).

    `match_run_id` is propagated onto each new row's `match_run_id`
    column. Backfilled rows from `backfill_*` paths leave it None
    (no run row to point at, the matcher pre-dates the table); the
    phase-5b persistence path passes the active run's id so the
    matches are linked to the run that produced them.
    """
    if not rows:
        return 0

    # Pre-load the existing identity keys for this (candidate, type)
    # in one query so we don't do an N+1 against the unique constraint.
    existing_keys: set[str] = {
        k for (k,) in db.execute(
            select(Match.match_key).where(
                Match.candidate_id == candidate_id,
                Match.match_type == match_type,
            ),
        ).all()
    }

    inserted = 0
    skipped_no_key = 0
    skipped_duplicate = 0

    for row in rows:
        key = _row_identity(row, match_type)
        if key is None:
            skipped_no_key += 1
            continue
        if key in existing_keys:
            skipped_duplicate += 1
            continue

        charity_name = (row.get("charity_name") or "").strip()
        # Advertised rows might not always have charity_name (some
        # exec-search firms emit just role_title pre-detail-enrich).
        # Fall back to role_title so we still satisfy NOT NULL — better
        # to surface the role title than leave the row out entirely.
        if not charity_name and match_type == "advertised":
            charity_name = (row.get("role_title") or "").strip()
        if not charity_name:
            charity_name = "(unknown)"

        match = Match(
            candidate_id=candidate_id,
            match_type=match_type,
            match_key=key,
            charity_name=charity_name,
            match_score=_coerce_int(row.get("match_score")),
            has_evidence=_coerce_bool(row.get("has_evidence")),
            closing_status=(row.get("closing_status") or "").strip() or None,
            payload_json=dict(row),
            # match_run_id is None for backfilled rows (no run to
            # point at); the phase-5b persistence path passes a real
            # run id when a fresh matcher invocation is the source.
            match_run_id=match_run_id,
        )
        db.add(match)
        inserted += 1
        existing_keys.add(key)  # protect against duplicate keys WITHIN this CSV

    if inserted:
        db.flush()

    log.info(
        "matches_backfill candidate=%s type=%s inserted=%d "
        "skipped_no_key=%d skipped_duplicate=%d",
        candidate_id, match_type, inserted, skipped_no_key, skipped_duplicate,
    )
    return inserted


def _csv_path_for(candidate: Candidate, match_type: str) -> Optional[str]:
    """Return the CSV path stored on the candidate for the given type,
    or None if the candidate has no CSV configured for it."""
    if match_type == "unadvertised":
        return candidate.matches_csv_path
    if match_type == "advertised":
        return candidate.advertised_matches_csv_path
    return None


def backfill_candidate_csv_if_needed(
    db: Session,
    candidate: Candidate,
    match_type: str,
) -> int:
    """Ingest a single candidate's CSV iff the matches table has no
    rows yet for that (candidate, match_type) pair.

    The on-demand entry point used by the matches API endpoint —
    keeps the per-request cost at zero once a candidate has been
    backfilled. Returns the count of rows ingested (0 if rows
    already existed, or the CSV file is missing).
    """
    has_rows = db.execute(
        select(Match.id).where(
            Match.candidate_id == candidate.id,
            Match.match_type == match_type,
        ).limit(1),
    ).first() is not None
    if has_rows:
        return 0

    csv_path_str = _csv_path_for(candidate, match_type)
    if not csv_path_str:
        return 0

    csv_path = _resolve_csv_path(csv_path_str)
    rows = _read_csv_rows(csv_path)
    if not rows:
        return 0

    inserted = _ingest_csv_rows(db, candidate.id, match_type, rows)
    if inserted:
        db.commit()
    return inserted


def backfill_all(db: Session) -> dict[str, dict[str, int]]:
    """Sweep every candidate's advertised + unadvertised CSV into the
    matches table.

    Intended for one-shot use — either from a script invoked once
    after deploy, or from the application lifespan hook on first run.
    Idempotent in aggregate: candidates already backfilled are no-ops.

    Returns a `{candidate_id: {match_type: rows_inserted}}` map for
    operator visibility.
    """
    out: dict[str, dict[str, int]] = {}
    for candidate in db.execute(select(Candidate)).scalars().all():
        per_type: dict[str, int] = {}
        for match_type in ("unadvertised", "advertised"):
            inserted = backfill_candidate_csv_if_needed(
                db, candidate, match_type,
            )
            if inserted:
                per_type[match_type] = inserted
        if per_type:
            out[candidate.id] = per_type
    return out
