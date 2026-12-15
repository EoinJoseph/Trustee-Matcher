"""
Matches API routes.

Read-only access to the matches the matcher pipeline produced. As of
M1.1 phase 5 the source of truth is the `matches` table; this
endpoint reads from it and serves rows as JSON, with optional filters.

Each candidate's matches table has rows for up to two match types:

- **unadvertised** — small UK charities (under £1M income) with
  evidence of an open trustee vacancy on their own website.
  Schema: charity_name, has_evidence, evidence_quote, closing_status
  etc. Read by default.
- **advertised** — current open vacancies pulled from public job
  boards (Reach, NCVO, Third Sector, ArtsJobs). Schema: role_title,
  charity_name, location, time_commitment, source, match_reasons.
  Selected with `?type=advertised`.

Endpoints:

    GET    /api/candidates/{candidate_id}/matches
                                              → unadvertised (default)
    GET    /api/candidates/{candidate_id}/matches?type=advertised
                                              → advertised
    GET    /api/candidates/{candidate_id}/matches?status=open
                                              → filter by closing_status (unadvertised)
    GET    /api/candidates/{candidate_id}/matches?has_evidence=true
                                              → only evidence-bearing rows

All routes require an authenticated researcher (see
app.core.deps.current_user).

CSV → DB transition (M1.1 phase 5):
    The matcher pipeline still writes CSVs for now (debug artifact;
    the writer side migrates in a follow-up commit). For each request
    we lazily backfill the candidate's CSV into the matches table on
    first read — see `app.db.matches_backfill`. Idempotent: once a
    candidate's rows are in the DB, subsequent requests skip the
    backfill check at zero cost.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import current_user
from app.core.new_matches import is_new_close
from app.core.ownership import visible_candidate
from app.db import get_db
from app.db.matches_backfill import backfill_candidate_csv_if_needed
from app.db.models import Match, MatchRun

router = APIRouter(prefix="/api/candidates", tags=["matches"])


# Project root resolution — matches.py at backend/app/api/matches.py.
# Hop up four parents: api → app → backend → project root.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def _resolve_csv_path(matches_csv_path: str) -> Path:
    """Resolve a Candidate.matches_csv_path against the project root.

    Used only for the `last_updated` mtime fallback now that rows
    live in the DB. Once the matcher's writer side migrates we'll be
    able to derive `last_updated` from the matches' own
    `updated_at` and stop touching the filesystem here at all.
    """
    p = Path(matches_csv_path)
    if not p.is_absolute():
        p = _PROJECT_ROOT / p
    return p


def _csv_mtime_iso(csv_path: Path) -> Optional[str]:
    """Return the CSV's last-modified timestamp as an ISO 8601 UTC
    string, or None if the file doesn't exist.

    Frontend uses this for "Data updated: ..." display. We still
    surface CSV mtime rather than max(matches.updated_at) because the
    matcher's writer side hasn't migrated yet — the DB rows' timestamps
    record the BACKFILL, not the matcher run. Once the writer migrates,
    swap to a query on Match.updated_at.
    """
    if not csv_path.exists():
        return None
    mtime = csv_path.stat().st_mtime
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()


def _latest_source_csv_iso() -> Optional[str]:
    """Timestamp the frontend uses to decide whether to show the
    "Sources are newer than this candidate's last scoring run" warning.

    Prefers `last_successful_completed_at` from the global advertised
    status — only set when a full refresh-all completes cleanly, so a
    cancelled or partial refresh doesn't trip the warning. Without
    this preference, a cancelled refresh that scraped 4 of 7 sources
    would update 4 CSV mtimes and the warning would fire on every
    candidate's matches view, even though the refresh never finished
    rescoring anyone — misleading the researcher into thinking they
    need to per-candidate Re-score (the refresh-all would handle them
    all in one go IF it completed cleanly).

    Falls back to raw CSV mtime for installs that haven't yet recorded
    a successful refresh under the new schema. Honest but imprecise —
    same fallback shape as the sources-freshness endpoint.
    """
    # First-choice: the trustworthy "last fully-completed refresh"
    # marker. Same source of truth as the sources-freshness endpoint,
    # so the per-candidate matches view and the candidates list page
    # agree on what counts as "fresh".
    try:
        from app.matcher.advertised_run_status import read_global_status
        global_status = read_global_status() or {}
        last_successful = global_status.get("last_successful_completed_at")
        if last_successful:
            return last_successful
    except Exception:
        # If the status module is unavailable for any reason, fall
        # through to the CSV-mtime path rather than crash the matches
        # endpoint.
        pass

    # Fallback: raw CSV mtime. Used pre-first-success, or if the
    # global status file is somehow missing.
    sources_dir = _PROJECT_ROOT / "outputs"
    if not sources_dir.exists():
        return None
    latest: Optional[float] = None
    for p in sources_dir.glob("*_trustee_roles.csv"):
        try:
            m = p.stat().st_mtime
            if latest is None or m > latest:
                latest = m
        except OSError:
            continue
    if latest is None:
        return None
    return datetime.fromtimestamp(latest, tz=timezone.utc).isoformat()


def _last_scored_iso(
    db: Session,
    candidate_id: str,
    match_type: str,
) -> Optional[str]:
    """ISO 8601 timestamp of the most recent completed MatchRun for
    this (candidate, type), or None if no run has ever completed.

    Reads `MatchRun.completed_at` rather than `Match.updated_at`
    because the latter changes on every backfill ingest (which is a
    no-op write from the researcher's perspective), while
    completed_at only changes when the matcher actually runs.
    """
    completed_at = db.execute(
        select(func.max(MatchRun.completed_at)).where(
            MatchRun.candidate_id == candidate_id,
            MatchRun.mode == match_type,
            MatchRun.completed_at.is_not(None),
        ),
    ).scalar()
    if completed_at is None:
        return None
    # SQLAlchemy returns a timezone-naive datetime for SQLite; coerce
    # to UTC so the wire format stays consistent with everything else
    # in the API. Postgres preserves the timezone natively.
    if completed_at.tzinfo is None:
        completed_at = completed_at.replace(tzinfo=timezone.utc)
    return completed_at.isoformat()


def _coerce_bool(value: str) -> Optional[bool]:
    """Lenient string-to-bool for the has_evidence query param.

    Accepts true / false / yes / no / 1 / 0 (case-insensitive).
    Returns None for anything we don't recognise — caller decides
    how to respond (typically: ignore the filter).
    """
    s = value.strip().lower()
    if s in {"true", "yes", "1", "t", "y"}:
        return True
    if s in {"false", "no", "0", "f", "n"}:
        return False
    return None


@router.get("/{candidate_id}/matches")
def list_matches(
    candidate_id: str,
    user: str = Depends(current_user),
    type_: str = Query(
        "unadvertised",
        alias="type",
        description="Which matches CSV to read: 'unadvertised' (default) or 'advertised'.",
    ),
    status_: Optional[str] = Query(
        None,
        alias="status",
        description="Filter by closing_status: open / expired / no date / unparseable. "
        "Only applied to the unadvertised CSV.",
    ),
    has_evidence: Optional[str] = Query(
        None,
        description="Filter by has_evidence flag (true / false). "
        "Only applied to the unadvertised CSV.",
    ),
    db: Session = Depends(get_db),
) -> dict:
    """Return all matches for `candidate_id`, optionally filtered.

    The response shape is intentionally simple JSON — list of row
    dicts plus a small summary object — so the frontend can render
    a card list directly without any extra reshaping. Row dicts
    have different shapes for advertised vs unadvertised; the
    frontend dispatches on `type` and renders accordingly.

    Two distinct 404 cases the frontend can disambiguate by `detail`:
      - Unknown candidate (no row in DB).
      - Known candidate but no matches CSV yet (matcher hasn't run).
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    # Validate match_type up front — both advertised and unadvertised
    # need the same gate before we hit the DB.
    if type_ not in ("advertised", "unadvertised"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown matches type {type_!r}. Use 'advertised' or 'unadvertised'.",
        )

    if type_ == "advertised" and not candidate.advertised_matches_csv_path:
        # The candidate hasn't been configured with an advertised CSV
        # path yet — same 404 contract the previous CSV-only code used,
        # so the frontend's distinct branches keep working.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No advertised matches CSV configured for {candidate_id!r}."
            ),
        )

    # Lazy CSV → DB backfill: if no rows exist for this (candidate,
    # type), ingest the candidate's CSV into the matches table on
    # demand. Idempotent — once rows exist the call is a no-op.
    # (The matcher's writer side hasn't migrated yet; this is the
    # bridge that keeps existing CSVs accessible until it does.)
    backfill_candidate_csv_if_needed(db, candidate, type_)

    all_match_rows = db.execute(
        select(Match)
        .where(Match.candidate_id == candidate_id, Match.match_type == type_)
        .order_by(Match.match_score.desc().nullslast(), Match.id),
    ).scalars().all()

    if not all_match_rows:
        # No DB rows AND backfill produced nothing. We split into two
        # cases the frontend renders differently — task #114:
        #
        #   (a) Matcher has NEVER run for this candidate × type
        #       (no completed MatchRun). Surface a 404 so the
        #       frontend shows the "Run unadvertised match" /
        #       "Score this candidate" CTA — the existing
        #       "no-csv" branch.
        #
        #   (b) Matcher HAS run but produced zero matches (e.g.
        #       sparse brief + niche cause). Return a 200 with
        #       `matches: []` + last_scored_at so the frontend
        #       can render the distinct "0 results — try a more
        #       detailed brief" empty state. Previously this
        #       bounced researchers back to the never-ran CTA,
        #       making it look like the matcher had silently
        #       failed to even start. Surfaced 19 May 2026 with
        #       Brendan's sparse "equestrian cahrity" brief.
        completed_run_at = _last_scored_iso(db, candidate_id, type_)
        if completed_run_at is None:
            # Case (a) — never run. Existing 404 contract preserved.
            csv_path_str = (
                candidate.matches_csv_path
                if type_ == "unadvertised"
                else candidate.advertised_matches_csv_path
            )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f"No matches in DB for {candidate_id!r} "
                    f"(and no usable CSV at {csv_path_str}). "
                    f"Run the matcher for {candidate_id!r} to generate them."
                ),
            )

        # Case (b) — ran with zero results. Return the same response
        # shape the populated path returns so the frontend doesn't
        # have to special-case schema. Summary fields that need a
        # row count fall back to 0; last_updated falls back to the
        # last completed MatchRun timestamp.
        csv_path_str = (
            candidate.matches_csv_path
            if type_ == "unadvertised"
            else candidate.advertised_matches_csv_path
        )
        last_updated = (
            _csv_mtime_iso(_resolve_csv_path(csv_path_str)) if csv_path_str else None
        ) or completed_run_at
        source_refreshed_at = (
            _latest_source_csv_iso() if type_ == "advertised" else None
        )
        if type_ == "unadvertised":
            empty_summary = {
                "total": 0,
                "evidence": 0,
                "no_evidence": 0,
                "last_updated": last_updated,
                "last_scored_at": completed_run_at,
            }
        else:
            empty_summary = {
                "total": 0,
                "last_updated": last_updated,
                "last_scored_at": completed_run_at,
                "source_refreshed_at": source_refreshed_at,
            }
        return {
            "candidate": candidate_id,
            "user": user,
            "type": type_,
            "summary": empty_summary,
            "matches": [],
        }

    # Each row's `payload_json` carries the original CSV-shape dict,
    # exactly what the frontend used to consume. Round-tripping
    # through the JSON column means we don't break the frontend
    # contract on this commit — same response shape, just sourced
    # from the DB. Filters operate against the queryable scalar
    # columns on the ORM rows below; the response then derives
    # `payload_json` from whichever rows survive.

    # `last_updated` still comes from the CSV mtime for now (the
    # backfill timestamps don't reflect when the matcher last ran;
    # they reflect when we first ingested). This becomes a query on
    # Match.updated_at once the matcher's writer side migrates.
    csv_path_str = (
        candidate.matches_csv_path
        if type_ == "unadvertised"
        else candidate.advertised_matches_csv_path
    )
    last_updated = (
        _csv_mtime_iso(_resolve_csv_path(csv_path_str)) if csv_path_str else None
    )

    # Two timestamps the frontend renders prominently so the
    # researcher can answer two distinct questions at a glance:
    #   - "How fresh is the underlying source data?"
    #     → source_refreshed_at (advertised only — for unadvertised
    #       the source is the CCEW/OSCR/CCNI registers which change
    #       infrequently and aren't surfaced here)
    #   - "When was THIS candidate last scored?"
    #     → last_scored_at (max MatchRun.completed_at for this
    #       candidate + type)
    #
    # If last_scored_at < source_refreshed_at, the researcher knows
    # they should re-score against the newer source data.
    last_scored_at = _last_scored_iso(db, candidate_id, type_)
    source_refreshed_at = (
        _latest_source_csv_iso() if type_ == "advertised" else None
    )

    # Summary describes the FULL dataset (everything the matcher scanned),
    # not whatever subset survives the query filters. The shape varies
    # by type to match the previous CSV-backed contract:
    #   - unadvertised: total / evidence / no_evidence / last_updated
    #   - advertised:   total / last_updated (no evidence column)
    if type_ == "unadvertised":
        n_evidence_total = sum(
            1 for m in all_match_rows if m.has_evidence is True
        )
        summary = {
            "total": len(all_match_rows),
            "evidence": n_evidence_total,
            "no_evidence": len(all_match_rows) - n_evidence_total,
            "last_updated": last_updated,
            "last_scored_at": last_scored_at,
        }
    else:
        summary = {
            "total": len(all_match_rows),
            "last_updated": last_updated,
            "last_scored_at": last_scored_at,
            "source_refreshed_at": source_refreshed_at,
        }

    # Optional filters apply only to the unadvertised flow — the
    # advertised payload doesn't have closing_status / has_evidence.
    # Filters operate against the queryable scalar columns on the
    # ORM rows, then we resolve back to payload dicts for the
    # response. (The DB query could push these filters into SQL but
    # the per-candidate row counts are small — typically <500 — so
    # in-Python filtering is simpler and lets us preserve the
    # original ordering.)
    rows = all_match_rows
    if type_ == "unadvertised":
        if status_ is not None:
            rows = [m for m in rows if (m.closing_status or "") == status_]

        if has_evidence is not None:
            wanted = _coerce_bool(has_evidence)
            if wanted is not None:
                rows = [m for m in rows if m.has_evidence is wanted]

    return {
        "candidate": candidate_id,
        "user": user,  # echo back so the frontend can confirm session
        "type": type_,
        "summary": summary,
        # `is_new`: a role scoring 80%+ found since the researcher's
        # previous visit (27 Nov 2026, app/core/new_matches.py).
        "matches": [
            {**m.payload_json, "is_new": is_new_close(m.payload_json or {}, m.match_score, candidate.prev_opened_at)}
            if type_ == "advertised" else m.payload_json
            for m in rows
        ],
    }
