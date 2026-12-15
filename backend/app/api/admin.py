"""
Admin API routes.

Endpoints reserved for TU operations staff (and Eoin during build) —
data exports, cross-candidate aggregations, anything that crosses the
boundary of "one researcher looking at one candidate."

Auth: requires a signed-in researcher whose email is in
`settings.admin_emails`. See `app.core.deps.current_admin`.

Right now the only admin endpoint is feedback export, but the
prefix is reserved for future tools (e.g. matcher quality
dashboards, candidate-pool stats, source-coverage reports).

Endpoints:

    GET  /api/admin/feedback
                                              → all feedback rows,
                                                JSON by default,
                                                CSV with ?format=csv
    GET  /api/admin/cost/summary
                                              → API spend summary
                                                (today + cumulative)
                                                read from
                                                outputs/api_cost_log.csv
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.deps import current_admin, current_user
from app.db import get_db
from app.db.models import MatchFeedback

router = APIRouter(prefix="/api/admin", tags=["admin"])


# Columns emitted in CSV mode. Order matters — we want the most
# useful-for-analysis columns first so a researcher scrolling the
# spreadsheet doesn't have to scrub right to see ratings.
_CSV_FIELDS = [
    "candidate_id",
    "match_type",
    "rating",
    "charity_number",
    "comment",
    "user_email",
    "created_at",
    "updated_at",
]


def _serialise_row(row: MatchFeedback) -> dict:
    """One feedback row → a flat dict ready for JSON or CSV emission.
    Timestamps go out as ISO strings so the wire format is portable.
    """
    return {
        "candidate_id": row.candidate_id,
        "match_type": row.match_type,
        "rating": row.rating,
        "charity_number": row.charity_number,
        "comment": row.comment,
        "user_email": row.user_email,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _parse_iso(value: str) -> datetime:
    """Parse an ISO 8601 string into a tz-aware datetime, raising 400
    if the format isn't recognised. Accepts both timezone-aware and
    naive forms (naive is treated as UTC).
    """
    try:
        # fromisoformat handles "...+00:00" and bare "...T12:34:56" but
        # NOT trailing-Z; normalise that to +00:00 so curl-friendly
        # timestamps work without extra coaxing.
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        dt = datetime.fromisoformat(value)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Could not parse timestamp {value!r}. Use ISO 8601 "
                f"(e.g. 2026-05-01T00:00:00Z)."
            ),
        ) from e
    return dt


@router.get("/feedback")
def export_feedback(
    admin: str = Depends(current_admin),  # noqa: ARG001 — auth gate
    candidate_id: Optional[str] = Query(
        None,
        description="Restrict to one candidate's feedback. Omit for all.",
    ),
    match_type: Optional[str] = Query(
        None,
        description="'advertised' or 'unadvertised'. Omit for both.",
    ),
    rating: Optional[str] = Query(
        None,
        description="'up' or 'down'. Omit for both.",
    ),
    since: Optional[str] = Query(
        None,
        description=(
            "Only rows updated AT OR AFTER this ISO 8601 timestamp. "
            "Useful for incremental fetching; pass the previous "
            "max(updated_at)."
        ),
    ),
    format_: str = Query(
        "json",
        alias="format",
        description="'json' (default) or 'csv'.",
    ),
    db: Session = Depends(get_db),
):
    """Return all feedback rows matching the filters.

    Defaults to JSON; pass `?format=csv` for a downloadable CSV
    (Content-Disposition set so a browser hit downloads rather than
    renders raw text).

    Filters compose as AND — passing candidate_id=casey&rating=down
    returns Casey's down-votes only. No filter at all returns
    everything (use the since= cursor for incremental fetches).
    """
    query = db.query(MatchFeedback)

    if candidate_id is not None:
        query = query.filter(MatchFeedback.candidate_id == candidate_id)
    if match_type is not None:
        query = query.filter(MatchFeedback.match_type == match_type)
    if rating is not None:
        query = query.filter(MatchFeedback.rating == rating)
    if since is not None:
        query = query.filter(MatchFeedback.updated_at >= _parse_iso(since))

    rows = query.order_by(MatchFeedback.updated_at.desc()).all()

    if format_ == "csv":
        # Stream CSV through StringIO. Volumes here are small (~hundreds
        # of rows tops in the foreseeable future) so building in memory
        # is fine — switch to a real streaming writer if we ever cross
        # ~50k rows.
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=_CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow(_serialise_row(row))
        buf.seek(0)
        filename = (
            f"feedback_{candidate_id or 'all'}_"
            f"{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.csv"
        )
        return StreamingResponse(
            iter([buf.read()]),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )

    if format_ != "json":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown format {format_!r}. Use 'json' or 'csv'.",
        )

    return {
        "count": len(rows),
        "filters": {
            "candidate_id": candidate_id,
            "match_type": match_type,
            "rating": rating,
            "since": since,
        },
        "feedback": [_serialise_row(r) for r in rows],
    }


# -----------------------------------------------------------
# GET /api/admin/cost/summary — API spend visibility
# -----------------------------------------------------------
#
# Reads outputs/api_cost_log.csv (written by claude_evaluator and
# advertised_evaluator on every API call) and returns aggregated
# totals so a researcher / TU finance can see what we're spending.
#
# Authenticated researcher access (not admin-gated). Cost
# transparency is a feature for everyone using the tool, not a
# privileged operation. Header chip + per-run banner both feed
# from this endpoint.

@router.get("/cost/summary", tags=["cost"])
def cost_summary(
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Return aggregated API spend.

    Shape:

        {
          "today":     {"calls": int, "usd": float, "gbp": float, ...},
          "all_time":  {"calls": int, "usd": float, "gbp": float, ...}
        }

    The frontend's header chip reads `today.gbp`. The per-run banner
    reads from the per-candidate run-status file (which contains
    `last_run_cost_*` fields written by the matcher), not this
    endpoint — keeping per-run data on the run record means
    re-renders don't need a global cost lookup.

    Gate: any authenticated researcher can read this. Cost
    transparency is a feature for everyone using the tool, not a
    privileged operation — TU asked specifically for the cost chip
    so researchers stay aware of what each run spends. Previously
    admin-gated as a conservative default; flipped to `current_user`
    now that the chip is shipped and proven harmless.
    """
    # Lazy import — the matcher package isn't on the API's normal
    # import path; pulling it in only for this endpoint keeps the
    # dependency edge minimal.
    import sys
    from pathlib import Path
    matcher_dir = Path(__file__).resolve().parents[1] / "matcher"
    if str(matcher_dir) not in sys.path:
        sys.path.insert(0, str(matcher_dir))
    from cost_tracker import USD_TO_GBP, spend_by_candidate, summarise_all, summarise_today

    from app.core.ownership import filter_candidates, is_admin
    from app.db.models import Candidate

    # Per-researcher totals (4 Nov 2026). A researcher sees spend on
    # their own candidates (plus legacy shared ones). Admins see
    # everything, and a split by owner for the future CEO cost view.
    if not is_admin(user):
        ids = {c.id for c in filter_candidates(db.query(Candidate.id, Candidate.owner_email), user)}
        return {
            "today": summarise_today(candidate_ids=ids),
            "all_time": summarise_all(candidate_ids=ids),
        }

    owners = {c.id: (c.owner_email or "shared") for c in db.query(Candidate.id, Candidate.owner_email)}

    def split(since=None) -> dict:
        out: dict[str, float] = {}
        for cid, usd in spend_by_candidate(since=since).items():
            who = owners.get(cid, "unattributed") if cid else "unattributed"
            out[who] = out.get(who, 0.0) + usd
        return {k: {"usd": round(v, 4), "gbp": round(v * USD_TO_GBP, 4)} for k, v in sorted(out.items())}

    day_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "today": summarise_today(),
        "all_time": summarise_all(),
        "by_owner": {"today": split(day_start), "all_time": split()},
    }
